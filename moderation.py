"""Confiance et sécurité : règles de la communauté, signalements, sanctions, contestations, certification.

Inspiré de la façon de faire de TikTok : des règles publiques que chaque vendeur accepte, des signalements
par les clients, une échelle de sanctions (avertissement → lives suspendus quelques jours → compte suspendu
→ bannissement), des « points » qui s'effacent au bout de 90 jours, et le droit de contester une sanction.
Les modérateurs sont l'administrateur LivraPlus et la boutique gestionnaire (L'UNIK)."""
import re
import unicodedata
from datetime import datetime, timedelta

from models import db, Boutique, Live, LiveMessage, Sanction, Signalement

REGLES_VERSION = 1
POINTS_DUREE = timedelta(days=90)          # une sanction compte 90 jours, puis s'efface du dossier
DELAI_CONTESTATION = timedelta(days=30)
SEUIL_REVUE = 3                            # signalements de personnes différentes → live retiré du fil, à vérifier
FENETRE_REVUE = timedelta(minutes=30)
MAX_SIGNALEMENTS_HEURE = 10

# ---- Les règles (codes utilisés pour les signalements et les sanctions) ----
REGLES = [
    ('respect', 'Respect et sécurité',
     "Pas de violence, de menaces, d’insultes, de harcèlement ni de propos haineux ou discriminatoires "
     "(origine, ethnie, religion, sexe, handicap…). On ne pousse personne à se faire du mal."),
    ('adulte', 'Contenus pour adultes',
     "Pas de nudité, de contenu sexuel ni de tenue ou de geste à caractère sexuel pendant les lives "
     "et sur les photos d’articles."),
    ('mineurs', 'Protection des mineurs',
     "La personne qui anime un live doit avoir 18 ans ou plus. Aucun contenu qui met en danger, exploite "
     "ou expose un enfant. Pas de vente aux mineurs de produits réservés aux adultes."),
    ('arnaque', 'Arnaques et fraude',
     "Pas de faux articles, de commande payée jamais livrée, de faux avis, de fausses promotions, de faux "
     "concours, d’usurpation d’identité (se faire passer pour une autre boutique ou une marque) ni de "
     "demande d’argent hors commande."),
    ('interdit', 'Produits interdits',
     "Interdits à la vente : armes et munitions, explosifs, drogues et produits stupéfiants, médicaments "
     "sans autorisation (dont tramadol), faux billets et faux documents, produits volés, animaux sauvages "
     "protégés, produits dangereux ou périmés, contrefaçons, produits éclaircissants interdits, et tout ce "
     "que la loi interdit."),
    ('verite', 'Annonces honnêtes',
     "Les photos et vidéos montrent le vrai produit. Le prix annoncé est le prix réel. Les tailles, couleurs, "
     "quantités et délais de livraison annoncés sont respectés."),
    ('vie_privee', 'Vie privée',
     "Ne publiez pas le numéro, l’adresse ou les informations d’une autre personne. Ne filmez personne "
     "sans son accord."),
    ('propriete', 'Droits d’auteur et marques',
     "N’utilisez pas les vidéos, photos ou musiques d’autres personnes sans droit. Pas de contrefaçon de marque."),
    ('spam', 'Spam et manipulation',
     "Pas de faux spectateurs, faux cœurs ou faux commentaires, pas de messages répétés, pas de liens "
     "trompeurs ni de publicité pour d’autres services."),
    ('qualite', 'Qualité des lives',
     "Un live montre vraiment les articles en direct : pas d’image fixe ni de vidéo enregistrée qui tourne "
     "en boucle en se faisant passer pour un direct."),
]
REGLES_DICT = {code: titre for code, titre, _ in REGLES}
MOTIFS = dict(REGLES_DICT, autre='Autre')

TYPES_SANCTION = {
    'avertissement': 'Avertissement',
    'live_suspendu': 'Lives suspendus',
    'compte_suspendu': 'Compte suspendu',
    'banni': 'Compte banni définitivement',
}
# Échelle recommandée selon le nombre de points (sanctions des 90 derniers jours)
ECHELLE = [
    ('avertissement', None),
    ('live_suspendu', 1),
    ('live_suspendu', 7),
    ('compte_suspendu', 30),
    ('banni', None),
]
GRAVES = {'mineurs', 'interdit'}            # motifs graves : on saute directement à la suspension du compte

# ---- Filtre automatique des commentaires (insultes, coordonnées, liens) ----
_MOTS_INTERDITS = ['connard', 'connasse', 'salope', 'pute', 'putain', 'encule', 'enculé', 'batard', 'bâtard', 'fdp',
                   'ntm', 'nique', 'pd', 'tapette', 'negre', 'nègre', 'sale race', 'va mourir', 'je vais te tuer']
_INTERDITS_PRODUITS = ['pistolet', 'fusil', 'munition', 'arme a feu', 'cannabis', 'chanvre indien', 'cocaine', 'cocaïne',
                       'heroine', 'tramadol', 'faux billet', 'faux billets', 'kalach', 'grenade']


def _normal(texte):
    t = unicodedata.normalize('NFKD', (texte or '').lower())
    return ''.join(c for c in t if not unicodedata.combining(c))


def commentaire_refuse(texte):
    """Raison pour laquelle un commentaire est refusé automatiquement, ou None."""
    t = _normal(texte)
    mots = set(re.findall(r"[a-z']+", t))
    for m in _MOTS_INTERDITS:
        mn = _normal(m)
        if (' ' in mn and mn in t) or mn in mots:
            return 'Ce message ne respecte pas les règles (respect).'
    if re.search(r'https?://|www\.|\.com\b|\.tg\b', t):
        return 'Les liens ne sont pas autorisés dans les commentaires.'
    return None


def produits_suspects(textes):
    """Mots de produits interdits trouvés dans des titres / noms d'articles (pour une vérification)."""
    trouves = set()
    for texte in textes:
        t = _normal(texte)
        for m in _INTERDITS_PRODUITS:
            if _normal(m) in t:
                trouves.add(m)
    return sorted(trouves)


# ---- Sanctions ----
def actives(boutique, type_=None, maintenant=None):
    maintenant = maintenant or datetime.utcnow()
    q = Sanction.query.filter(Sanction.boutique_id == boutique.id, Sanction.levee.is_(False),
                              db.or_(Sanction.fin.is_(None), Sanction.fin > maintenant))
    if type_:
        q = q.filter(Sanction.type.in_(type_ if isinstance(type_, (list, tuple, set)) else [type_]))
    return q.order_by(Sanction.debut.desc()).all()


def compte_bloque(boutique):
    """Sanction qui bloque le compte (suspendu ou banni), sinon None."""
    s = actives(boutique, ['compte_suspendu', 'banni'])
    return s[0] if s else None


def lives_bloques(boutique):
    """Sanction qui interdit les lives (lives suspendus, ou compte bloqué), sinon None."""
    s = actives(boutique, ['live_suspendu', 'compte_suspendu', 'banni'])
    return s[0] if s else None


def points(boutique, maintenant=None):
    maintenant = maintenant or datetime.utcnow()
    return Sanction.query.filter(Sanction.boutique_id == boutique.id, Sanction.levee.is_(False),
                                 Sanction.debut >= maintenant - POINTS_DUREE).count()


def recommandation(boutique, motif=None):
    """Sanction conseillée (type, jours) selon le dossier (points des 90 derniers jours) et la gravité."""
    n = points(boutique)
    if motif in GRAVES:
        n = max(n, 3)
    return ECHELLE[min(n, len(ECHELLE) - 1)]


def sanctionner(boutique, type_, motif, details='', jours=None, par=None, signalement=None, couper_live=True):
    """Pose une sanction. Coupe le live en cours si les lives ou le compte sont bloqués."""
    if type_ not in TYPES_SANCTION:
        raise ValueError('Sanction inconnue')
    maintenant = datetime.utcnow()
    fin = maintenant + timedelta(days=int(jours)) if jours and type_ in ('live_suspendu', 'compte_suspendu') else None
    if type_ == 'avertissement':
        fin = maintenant                                 # un avertissement ne bloque rien (mais compte un point)
    s = Sanction(boutique_id=boutique.id, type=type_, motif=motif if motif in MOTIFS else 'autre',
                 details=(details or '').strip()[:1000] or None, debut=maintenant, fin=fin, par=(par or '')[:120] or None,
                 signalement_id=signalement.id if signalement else None)
    db.session.add(s)
    if couper_live and type_ != 'avertissement':
        for live in Live.query.filter_by(boutique_id=boutique.id, statut='en_direct').all():
            live.statut, live.fin, live.interrompu = 'termine', maintenant, True
    if signalement:
        signalement.statut, signalement.traite_le, signalement.traite_par = 'traite', maintenant, (par or '')[:120] or None
        signalement.decision = TYPES_SANCTION[type_]
    db.session.commit()
    return s


def lever(sanction, par=None, raison=None):
    sanction.levee, sanction.levee_le = True, datetime.utcnow()
    sanction.levee_par = (par or '')[:120] or None
    if raison:
        sanction.levee_raison = raison.strip()[:300]
    db.session.commit()


def contester(sanction, texte):
    """Le vendeur conteste (30 jours après la sanction, une fois). Renvoie None ou un message d'erreur."""
    texte = (texte or '').strip()
    if len(texte) < 10:
        return 'Expliquez en quelques phrases pourquoi la sanction vous paraît injuste.'
    if sanction.appel_statut:
        return 'Cette sanction a déjà été contestée.'
    if datetime.utcnow() - sanction.debut > DELAI_CONTESTATION:
        return 'Le délai de 30 jours pour contester est dépassé.'
    sanction.appel_texte, sanction.appel_statut, sanction.appel_le = texte[:2000], 'en_attente', datetime.utcnow()
    db.session.commit()
    return None


def decider_contestation(sanction, accepter, par=None, reponse=None):
    sanction.appel_statut = 'acceptee' if accepter else 'refusee'
    sanction.appel_reponse = (reponse or '').strip()[:1000] or None
    if accepter:
        lever(sanction, par, 'Contestation acceptée')
    db.session.commit()


# ---- Signalements ----
def signaler(cible_type, boutique, motif, details='', cle=None, contact='', live=None, message=None):
    """Enregistre un signalement d'un client. Renvoie (signalement, None) ou (None, erreur)."""
    if motif not in MOTIFS:
        return None, 'Choisissez la règle qui n’est pas respectée.'
    maintenant = datetime.utcnow()
    if cle:
        recents = Signalement.query.filter(Signalement.signaleur == cle, Signalement.date >= maintenant - timedelta(hours=1)).count()
        if recents >= MAX_SIGNALEMENTS_HEURE:
            return None, 'Trop de signalements envoyés : réessayez plus tard.'
        deja = Signalement.query.filter_by(signaleur=cle, cible_type=cible_type, boutique_id=boutique.id,
                                           live_id=live.id if live else None,
                                           message_id=message.id if message else None).first()
        if deja:
            return None, 'Vous avez déjà signalé ceci. Merci, nous vérifions.'
    s = Signalement(cible_type=cible_type, boutique_id=boutique.id, live_id=live.id if live else None,
                    message_id=message.id if message else None, motif=motif, details=(details or '').strip()[:1000] or None,
                    contact=(contact or '').strip()[:120] or None, signaleur=cle, statut='ouvert', date=maintenant)
    db.session.add(s)
    db.session.flush()
    # Plusieurs personnes signalent le même live : il sort du fil public en attendant la vérification
    if live is not None and not live.en_revue:
        n = (db.session.query(db.func.count(db.distinct(Signalement.signaleur)))
             .filter(Signalement.live_id == live.id, Signalement.statut == 'ouvert',
                     Signalement.date >= maintenant - FENETRE_REVUE).scalar() or 0)
        if n >= SEUIL_REVUE:
            live.en_revue = True
    db.session.commit()
    return s, None


def signalement_auto(boutique, motif, details, live=None):
    """Signalement créé par LivraPlus (ex. produit interdit détecté dans un titre)."""
    s = Signalement(cible_type='live' if live else 'boutique', boutique_id=boutique.id, live_id=live.id if live else None,
                    motif=motif, details=details[:1000], signaleur='auto', statut='ouvert', date=datetime.utcnow())
    db.session.add(s)
    db.session.commit()
    return s


def rejeter(signalement, par=None):
    signalement.statut, signalement.traite_le = 'rejete', datetime.utcnow()
    signalement.traite_par, signalement.decision = (par or '')[:120] or None, 'Aucune infraction'
    if signalement.live_id:
        live = db.session.get(Live, signalement.live_id)
        if live and live.en_revue and not Signalement.query.filter_by(live_id=live.id, statut='ouvert').count():
            live.en_revue = False
    db.session.commit()


# ---- Certification (badge bleu) ----
CERTIFICATIONS = {'': 'Automatique (abonnement ≥ 5 000 F payé)', 'oui': 'Certifiée (accordée)', 'non': 'Non certifiée (retirée)'}


def certifier(boutique, choix):
    boutique.certification = choix if choix in ('oui', 'non') else None
    db.session.commit()


def accepter_regles(boutique):
    boutique.regles_version, boutique.regles_acceptees_le = REGLES_VERSION, datetime.utcnow()
    db.session.commit()


def regles_a_jour(boutique):
    return (boutique.regles_version or 0) >= REGLES_VERSION
