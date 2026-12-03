"""Lives de vente (application publique « LivraLive », nom provisoire : NOM_APPLI).

La boutique lance son live sur YouTube, Facebook ou TikTok (la vidéo passe par eux : pas de serveur
vidéo à payer pour l'instant) et colle le lien. Chez nous : la page du live (/live/<code>) avec la vidéo
intégrée quand la plateforme le permet (YouTube, Facebook ; TikTok : bouton pour ouvrir l'appli),
l'article épinglé et le bouton « Commander », les commentaires, les cœurs, le nombre de spectateurs,
et les commandes qui arrivent dans LivraPlus (source « Live »). Le jour où l'on prend notre propre
serveur vidéo, il suffira d'ajouter une plateforme « livraplus » : le reste ne change pas."""
import os
import re
import secrets
from datetime import datetime, timedelta
from urllib.parse import quote

from models import db, Article, Commande, Live, LiveMessage, LiveSpectateur

NOM_APPLI = os.environ.get('LIVE_NOM_APPLI') or 'LivraLive'
STATUTS = {'prevu': 'À venir', 'en_direct': 'En direct', 'termine': 'Terminé'}
PLATEFORMES = {'livralive': 'LivraLive (filmé dans l’application)', 'youtube': 'YouTube', 'facebook': 'Facebook', 'tiktok': 'TikTok',
               'instagram': 'Instagram', 'autre': 'Autre lien'}
PRESENCE = timedelta(seconds=35)          # un spectateur compte tant qu'il a donné signe de vie depuis…
PAUSE_MESSAGE = timedelta(seconds=3)       # un commentaire toutes les 3 secondes au plus par spectateur
MAX_ARTICLES = 60

_YOUTUBE = re.compile(r'(?:youtube\.com/(?:watch\?(?:.*&)?v=|live/|embed/|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})')


def plateforme_du_lien(lien):
    lien = (lien or '').lower()
    for code, motif in (('youtube', 'youtu'), ('facebook', 'facebook.com'), ('facebook', 'fb.watch'),
                        ('tiktok', 'tiktok.com'), ('instagram', 'instagram.com')):
        if motif in lien:
            return code
    return 'autre' if lien else None


def integration(live):
    """Comment montrer la vidéo : {'type': 'iframe', 'src': …} (YouTube, Facebook) ou {'type': 'lien', 'href': …}."""
    if live.plateforme == 'livralive':
        return {'type': 'livralive'}
    lien = (live.lien or '').strip()
    if not lien:
        return None
    m = _YOUTUBE.search(lien)
    if m:
        return {'type': 'iframe', 'src': f'https://www.youtube.com/embed/{m.group(1)}?autoplay=1&mute=1&playsinline=1&rel=0'}
    if 'facebook.com' in lien or 'fb.watch' in lien:
        return {'type': 'iframe', 'src': 'https://www.facebook.com/plugins/video.php?href=' + quote(lien, safe='') + '&show_text=false&autoplay=true&mute=1'}
    if lien.startswith(('https://', 'http://')):
        return {'type': 'lien', 'href': lien}
    return None


def nouveau_code():
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    for _ in range(20):
        code = ''.join(secrets.choice(alphabet) for _ in range(6))
        if not Live.query.filter_by(code=code).first():
            return code
    raise RuntimeError('Code de live introuvable')


def _ids_articles(boutique, ids):
    propres = []
    for i in ids or []:
        try:
            i = int(i)
        except (TypeError, ValueError):
            continue
        if i not in propres:
            propres.append(i)
    valides = {a.id for a in Article.query.filter(Article.boutique_id == boutique.id, Article.archive.is_(False),
                                                   Article.id.in_(propres or [0])).all()}
    return [i for i in propres if i in valides][:MAX_ARTICLES]


def enregistrer(boutique, live=None, titre='', lien='', articles=None, prevu_le=None, mode=None):
    """Crée ou modifie un live. Renvoie (live, None) ou (None, erreur)."""
    titre = (titre or '').strip()[:120]
    if not titre:
        return None, 'Donnez un titre au live (ex. « Arrivage robes wax »)'
    lien = (lien or '').strip()[:500]
    if lien and not lien.startswith(('https://', 'http://')):
        return None, 'Le lien du live doit commencer par https://'
    if live is None:
        live = Live(boutique_id=boutique.id, code=nouveau_code())
        db.session.add(live)
    if mode == 'livralive':                      # filmé dans LivraLive (notre propre live)
        live.titre, live.lien, live.plateforme = titre, None, 'livralive'
    else:
        live.titre, live.lien, live.plateforme = titre, lien or None, plateforme_du_lien(lien)
    live.articles = _ids_articles(boutique, articles)
    if live.epingle_id not in (live.articles or []):
        live.epingle_id = (live.articles or [None])[0]
    live.prevu_le = prevu_le
    db.session.commit()
    return live, None


def demarrer(live):
    live.statut, live.debut, live.fin = 'en_direct', datetime.utcnow(), None
    db.session.commit()


def terminer(live):
    live.statut, live.fin = 'termine', datetime.utcnow()
    db.session.commit()


def epingler(live, article_id):
    if article_id in (live.articles or []):
        live.epingle_id = article_id
        db.session.commit()
        return True
    return False


def articles_du_live(live):
    ids = live.articles or []
    par_id = {a.id: a for a in Article.query.filter(Article.id.in_(ids or [0]), Article.archive.is_(False)).all()}
    return [par_id[i] for i in ids if i in par_id]


def visible(article):
    """L'article peut-il être commandé en ligne ? (en ligne, ou montré dans un live à venir / en direct)"""
    if article.en_ligne:
        return True
    limite = datetime.utcnow() - timedelta(days=14)
    for live in Live.query.filter(Live.boutique_id == article.boutique_id, Live.statut.in_(('prevu', 'en_direct', 'termine'))).all():
        if live.statut == 'termine' and (not live.lien or not live.fin or live.fin < limite or live.interrompu):
            continue
        if article.id in (live.articles or []):
            return True
    return False


def fiche_article(a, reserves=None):
    """Ce que la page du live montre d'un article (prix, photo, choix taille / couleur, stock)."""
    import stock
    reserves = reserves if reserves is not None else stock.reserves(a.boutique_id)
    photos = [p for p in (a.photos_urls or []) if p]
    dispo = stock.disponible(a, None, reserves)
    return {'id': a.id, 'numero': a.numero, 'nom': a.nom, 'prix': a.prix, 'photo': photos[0] if photos else None,
            'options': a.options or {}, 'epuise': dispo is not None and dispo <= 0 and not a.suit_variantes,
            'description': (a.description or '')[:300]}


def presence(live, cle):
    """Le spectateur est là (appelé à chaque rafraîchissement). Renvoie le nombre de spectateurs."""
    maintenant = datetime.utcnow()
    if cle:
        s = LiveSpectateur.query.filter_by(live_id=live.id, cle=cle).first()
        if s:
            s.vu_a = maintenant
        else:
            db.session.add(LiveSpectateur(live_id=live.id, cle=cle, vu_a=maintenant))
    db.session.flush()
    n = LiveSpectateur.query.filter(LiveSpectateur.live_id == live.id, LiveSpectateur.vu_a >= maintenant - PRESENCE).count()
    if n > (live.spectateurs_max or 0):
        live.spectateurs_max = n
    db.session.commit()
    return n


def spectateurs(live):
    return LiveSpectateur.query.filter(LiveSpectateur.live_id == live.id,
                                       LiveSpectateur.vu_a >= datetime.utcnow() - PRESENCE).count()


def poster(live, texte, nom='', cle=None, de_boutique=False):
    """Commentaire. Renvoie (message, None) ou (None, erreur)."""
    texte = ' '.join((texte or '').split())[:200]
    if not texte:
        return None, 'Message vide'
    if live.statut == 'termine' and not de_boutique:
        return None, 'Le live est terminé'
    if not de_boutique:
        import moderation
        if cle and cle in (live.boutique.spectateurs_bloques or []):
            return None, 'La boutique a bloqué vos commentaires.'
        refus = moderation.commentaire_refuse(texte)
        if refus:
            return None, refus
    if not de_boutique and cle:
        dernier = (LiveMessage.query.filter_by(live_id=live.id, spectateur=cle)
                   .order_by(LiveMessage.id.desc()).first())
        if dernier and datetime.utcnow() - dernier.date < PAUSE_MESSAGE:
            return None, 'Doucement 🙂 : attendez quelques secondes'
    nom = ' '.join((nom or '').split())[:40] or ('Boutique' if de_boutique else 'Client')
    m = LiveMessage(live_id=live.id, nom=nom, texte=texte, de_boutique=de_boutique, spectateur=None if de_boutique else cle)
    db.session.add(m)
    db.session.commit()
    return m, None


def messages(live, depuis=0, avec_masques=False, limite=60):
    q = LiveMessage.query.filter(LiveMessage.live_id == live.id, LiveMessage.id > (depuis or 0))
    if not avec_masques:
        q = q.filter(LiveMessage.masque.is_(False))
    return list(reversed(q.order_by(LiveMessage.id.desc()).limit(limite).all()))


def coeur(live, combien=1):
    live.coeurs = (live.coeurs or 0) + max(1, min(int(combien or 1), 20))
    db.session.commit()
    return live.coeurs


def bilan(live):
    cmd = Commande.query.filter_by(boutique_id=live.boutique_id, live_id=live.id).filter(Commande.statut != 'annulee').all()
    return {'commandes': len(cmd), 'montant': sum(c.total or 0 for c in cmd),
            'messages': LiveMessage.query.filter_by(live_id=live.id, de_boutique=False).count(),
            'coeurs': live.coeurs or 0, 'spectateurs_max': live.spectateurs_max or 0}


def annoncer(live):
    """Prévient les clients abonnés aux nouveautés de la boutique : « … est en live ! »."""
    from flask import url_for
    import notifications
    from models import AbonnementNouveautes
    abonnes = AbonnementNouveautes.query.filter_by(boutique_id=live.boutique_id).all()
    if not abonnes:
        return 0
    return notifications.envoyer_abonnes(abonnes, f'🔴 {live.boutique.nom_boutique} est en live !', live.titre,
                                         url_for('live.regarder', code=live.code, _external=True), f'live-{live.id}', doux=False)
