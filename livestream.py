"""Notre propre live vidéo (LivraLive) : le téléphone du vendeur filme dans LivraLive et la vidéo part en direct
vers les téléphones des clients, sans YouTube ni TikTok.

La vidéo passe par un serveur vidéo spécialisé (LiveKit Cloud : palier gratuit pour démarrer, puis payant selon
le nombre de spectateurs). Les clés du serveur sont collées par l'administrateur dans « Administration →
Serveur vidéo » (enregistrées dans la base, rien à faire sur Render). LivraPlus donne à chacun un « jeton »
d'accès signé : le vendeur peut filmer, les spectateurs peuvent seulement regarder."""
import base64
import hashlib
import hmac
import json
import time

from models import db, Parametre

CLES = ('livekit_url', 'livekit_cle', 'livekit_secret')
DUREE_JETON = 6 * 3600


def _get(cle):
    p = db.session.get(Parametre, cle)
    return p.valeur if p else None


def config():
    """{'url', 'cle', 'secret'} si le serveur vidéo est branché, sinon None."""
    url, cle, secret = (_get(c) for c in CLES)
    if url and cle and secret:
        return {'url': url, 'cle': cle, 'secret': secret}
    return None


def branche():
    return config() is not None


def enregistrer_config(url, cle, secret):
    """Renvoie None, ou un message d'erreur. Secret vide = garder l'ancien."""
    url, cle, secret = (url or '').strip(), (cle or '').strip(), (secret or '').strip()
    if not url.startswith('wss://') or len(url) > 300:
        return 'L’adresse du serveur doit commencer par wss:// (ex. wss://mon-projet.livekit.cloud)'
    if not (3 <= len(cle) <= 200):
        return 'Clé API invalide'
    if not secret and not _get('livekit_secret'):
        return 'Collez le secret de l’API'
    for nom, valeur in (('livekit_url', url), ('livekit_cle', cle), ('livekit_secret', secret or _get('livekit_secret'))):
        p = db.session.get(Parametre, nom) or Parametre(cle=nom)
        p.valeur = valeur
        db.session.add(p)
    db.session.commit()
    return None


def debrancher():
    for nom in CLES:
        p = db.session.get(Parametre, nom)
        if p:
            db.session.delete(p)
    db.session.commit()


def salle(live):
    return f'livralive-{live.code}'


def _b64(donnees):
    return base64.urlsafe_b64encode(donnees).rstrip(b'=').decode()


def jeton(live, identite, nom, filmer=False, maintenant=None):
    """Jeton d'accès (JWT signé avec le secret) pour la salle du live. filmer=True : le vendeur."""
    c = config()
    if not c:
        return None
    maintenant = int(maintenant or time.time())
    entete = {'alg': 'HS256', 'typ': 'JWT'}
    contenu = {
        'iss': c['cle'], 'sub': identite[:120], 'name': (nom or identite)[:60], 'nbf': maintenant - 10,
        'exp': maintenant + DUREE_JETON, 'jti': f'{identite[:40]}-{maintenant}',
        'video': {'room': salle(live), 'roomJoin': True, 'canSubscribe': True, 'canPublish': bool(filmer),
                  'canPublishData': bool(filmer), 'roomAdmin': False},
    }
    partie = _b64(json.dumps(entete, separators=(',', ':')).encode()) + '.' + _b64(json.dumps(contenu, separators=(',', ':')).encode())
    signature = hmac.new(c['secret'].encode(), partie.encode(), hashlib.sha256).digest()
    return partie + '.' + _b64(signature)
