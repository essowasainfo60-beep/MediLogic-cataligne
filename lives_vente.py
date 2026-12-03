"""Outils de vente pendant un live : prix flash, commande par commentaire, réponses automatiques, code promo,
tirage au sort, meilleurs fans."""
import random
import re
import unicodedata
from datetime import datetime, timedelta

from models import db, Article, Commande, Live, LiveMessage

GARDE_FLASH = timedelta(minutes=30)     # le prix flash reste valable 30 min dans le panier (le temps de commander)
PAUSE_AUTO = timedelta(seconds=20)      # une réponse automatique du même genre toutes les 20 s au plus


def _normal(t):
    t = unicodedata.normalize('NFKD', (t or '').lower())
    return ''.join(c for c in t if not unicodedata.combining(c))


# ---------- Prix flash ----------
def lancer_flash(live, article_id, prix, minutes, quantite=None):
    """Prix spécial sur un article du live, pendant X minutes, éventuellement pour Y pièces. Renvoie None ou une erreur."""
    if article_id not in (live.articles or []):
        return "Choisissez un article du live"
    article = db.session.get(Article, article_id)
    try:
        prix, minutes = float(prix), int(minutes)
        quantite = int(quantite) if quantite not in (None, '') else None
    except (TypeError, ValueError):
        return 'Prix, durée ou quantité invalide'
    if not article or prix <= 0 or prix >= article.prix:
        return f"Le prix flash doit être plus bas que le prix normal ({article.prix:,.0f} F)".replace(',', ' ') if article else 'Article introuvable'
    if not 1 <= minutes <= 120 or (quantite is not None and not 1 <= quantite <= 9999):
        return 'Durée entre 1 et 120 minutes, quantité entre 1 et 9999'
    live.flash = {'article_id': article_id, 'prix': prix, 'fin': (datetime.utcnow() + timedelta(minutes=minutes)).isoformat(),
                  'quantite': quantite, 'restant': quantite}
    live.epingle_id = article_id
    db.session.commit()
    return None


def arreter_flash(live):
    live.flash = None
    db.session.commit()


def flash_actif(live):
    f = live.flash if live else None
    if not f:
        return None
    try:
        fin = datetime.fromisoformat(f['fin'])
    except (KeyError, ValueError, TypeError):
        return None
    if datetime.utcnow() >= fin or (f.get('quantite') is not None and (f.get('restant') or 0) <= 0):
        return None
    return dict(f, fin_dt=fin, secondes=int((fin - datetime.utcnow()).total_seconds()))


def flash_pour(live_id, article):
    """Prix flash applicable à cet article (live vu par le client), ou None."""
    live = db.session.get(Live, live_id) if live_id else None
    if not live or live.boutique_id != article.boutique_id or live.statut != 'en_direct':
        return None
    f = flash_actif(live)
    return (live, f) if f and f['article_id'] == article.id else None


def consommer_flash(live, quantite):
    """Réserve des pièces au prix flash. Renvoie None, ou un message si le stock flash ne suffit pas."""
    f = dict(live.flash or {})
    if f.get('quantite') is None:
        return None
    if (f.get('restant') or 0) < quantite:
        return f"Plus que {max(f.get('restant') or 0, 0)} au prix flash"
    f['restant'] = f['restant'] - quantite
    live.flash = f
    db.session.commit()
    return None


# ---------- Commander en commentant (« J'achète 3 », « je prends le 3 XL rouge x2 ») ----------
_ACHAT = re.compile(r"(?:j\W?ach[eè]te|je\s+prends?|je\s+veux|je\s+commande|je\s+r[eé]serve|commande|r[eé]serve|#)\s*(?:le\s+|la\s+|l'|n[°o]?\.?\s*)?(\d{1,4})\b", re.I)
_QTE = re.compile(r"\bx\s*(\d{1,3})\b|\b(\d{1,3})\s*(?:pi[eè]ces?|fois|exemplaires?)\b", re.I)


def intention_achat(live, texte):
    """Commentaire d'achat → {'article_id', 'numero', 'options': {option: valeur}, 'quantite', 'complet'} ou None."""
    m = _ACHAT.search(texte or '')
    if not m:
        return None
    numero = int(m.group(1))
    article = (Article.query.filter(Article.id.in_(live.articles or [0]), Article.numero == numero, Article.archive.is_(False)).first())
    if not article:
        return None
    reste = _normal((texte or '')[m.end():])
    options = {}
    for nom, valeurs in (article.options or {}).items():
        for v in valeurs:
            if re.search(r'(?<![a-z0-9])' + re.escape(_normal(v)) + r'(?![a-z0-9])', reste):
                options[nom] = v
                break
    q = _QTE.search(reste)
    quantite = int(q.group(1) or q.group(2)) if q else 1
    quantite = max(1, min(quantite, 99))
    return {'article_id': article.id, 'numero': numero, 'nom': article.nom, 'options': options, 'quantite': quantite,
            'complet': len(options) == len(article.options or {})}


# ---------- Réponses automatiques ----------
_QUESTIONS = [
    ('prix', re.compile(r'\b(prix|combien|c\s?est\s?combien|cest combien|tarif|cout|coute)\b')),
    ('dispo', re.compile(r'\b(dispo|disponible|reste|stock|encore)\b')),
    ('livraison', re.compile(r'\b(livr\w*|livreur|delai|envoi|expedi\w*)\b')),
    ('commande', re.compile(r'\b(comment (commander|acheter|payer)|payer|paiement)\b')),
]


def reponse_auto(live, texte):
    """Réponse de la boutique (automatique) à une question fréquente, ou None."""
    if not live.auto_reponses:
        return None
    t = _normal(texte)
    genre = next((g for g, motif in _QUESTIONS if motif.search(t)), None)
    if not genre:
        return None
    nom_auto = f"{live.boutique.nom_boutique} (réponse auto)"
    dernier = (LiveMessage.query.filter_by(live_id=live.id, de_boutique=True, nom=nom_auto)
               .order_by(LiveMessage.id.desc()).first())
    if dernier and datetime.utcnow() - dernier.date < PAUSE_AUTO:
        return None
    a = db.session.get(Article, live.epingle_id) if live.epingle_id else None
    f = flash_actif(live)
    if genre == 'prix' and a:
        prix = f['prix'] if f and f['article_id'] == a.id else a.prix
        texte_r = f"💰 n°{a.numero} {a.nom} : {prix:,.0f} F".replace(',', ' ') + (' (prix flash !)' if f and f['article_id'] == a.id else '') \
            + " · Touchez « Commander » ou écrivez « J'achète " + str(a.numero) + " »"
    elif genre == 'dispo' and a:
        import stock
        d = stock.disponible(a, None, stock.reserves(a.boutique_id))
        texte_r = (f"📦 n°{a.numero} {a.nom} : " + ('disponible' if d is None else (f'encore {d} en stock' if d > 0 else 'épuisé pour le moment')))
    elif genre == 'livraison':
        texte_r = "🛵 Livraison à domicile : choisissez votre quartier en validant la commande, les frais s'affichent avant de payer."
    elif genre == 'commande':
        texte_r = "🛍️ Touchez « Commander » sous l'article (ou écrivez « J'achète » + le numéro), puis validez votre panier : paiement à la livraison."
    else:
        return None
    m = LiveMessage(live_id=live.id, nom=nom_auto, texte=texte_r[:200], de_boutique=True)
    db.session.add(m)
    db.session.commit()
    return m


# ---------- Tirage au sort, fans ----------
def participants(live):
    """Spectateurs qui ont commenté (par clé) et clients qui ont commandé pendant le live."""
    vus, res = set(), []
    for m in LiveMessage.query.filter_by(live_id=live.id, de_boutique=False, masque=False).order_by(LiveMessage.id).all():
        cle = m.spectateur or m.nom
        if cle not in vus:
            vus.add(cle)
            res.append(m.nom)
    for c in Commande.query.filter_by(live_id=live.id).filter(Commande.statut != 'annulee').all():
        if ('cmd', c.client_telephone) not in vus:
            vus.add(('cmd', c.client_telephone))
            res.append(c.client_nom)
    return res


def tirage(live):
    gens = participants(live)
    if not gens:
        return None
    gagnant = random.choice(gens)
    live.gagnant = {'nom': gagnant, 'quand': datetime.utcnow().isoformat(), 'parmi': len(gens)}
    db.session.add(LiveMessage(live_id=live.id, nom=live.boutique.nom_boutique, de_boutique=True,
                               texte=f"🎉 Tirage au sort parmi {len(gens)} participant(s) : bravo {gagnant} !"[:200]))
    db.session.commit()
    return gagnant


def top_fans(live, n=3):
    lignes = (db.session.query(LiveMessage.nom, db.func.count(LiveMessage.id))
              .filter(LiveMessage.live_id == live.id, LiveMessage.de_boutique.is_(False), LiveMessage.masque.is_(False))
              .group_by(LiveMessage.nom).order_by(db.func.count(LiveMessage.id).desc()).limit(n).all())
    acheteurs = (db.session.query(Commande.client_nom, db.func.sum(Commande.total))
                 .filter(Commande.live_id == live.id, Commande.statut != 'annulee')
                 .group_by(Commande.client_nom).order_by(db.func.sum(Commande.total).desc()).limit(n).all())
    return {'commentateurs': [{'nom': nom, 'n': k} for nom, k in lignes],
            'acheteurs': [{'nom': nom} for nom, _ in acheteurs]}
