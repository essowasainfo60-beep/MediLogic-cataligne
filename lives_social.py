"""Côté social de LivraLive : s'abonner à une boutique (comme sur TikTok), rappels avant un live programmé.

Pas de compte client à créer : le téléphone est reconnu par une clé anonyme gardée dans sa session.
S'il accepte les notifications, il est aussi inscrit aux annonces de la boutique (nouveautés et lives)."""
import os
import threading
import time
from datetime import datetime, timedelta

from models import db, AbonneLive, AbonnementNouveautes, Boutique, Live

AVANT_RAPPEL = timedelta(minutes=15)
URL_PUBLIQUE = (os.environ.get('LIVRAPLUS_URL_PUBLIQUE') or 'https://cataligne.medilogicghp.com').rstrip('/')


def suit(boutique_id, cle):
    return bool(cle) and AbonneLive.query.filter_by(boutique_id=boutique_id, cle=cle).first() is not None


def nb_abonnes(boutique_id):
    return AbonneLive.query.filter_by(boutique_id=boutique_id).count()


def suivre(boutique, cle, oui=True, push=None):
    """S'abonne (ou se désabonne). push : abonnement de notifications du téléphone (facultatif)."""
    import notifications
    existant = AbonneLive.query.filter_by(boutique_id=boutique.id, cle=cle).first()
    if oui and not existant:
        db.session.add(AbonneLive(boutique_id=boutique.id, cle=cle))
    elif not oui and existant:
        db.session.delete(existant)
    db.session.commit()
    if oui and push:
        notifications.abonner_nouveautes(boutique.id, push, None)
    elif not oui and push and push.get('endpoint'):
        notifications.desabonner_nouveautes(boutique.id, push.get('endpoint'))
    return nb_abonnes(boutique.id)


def boutiques_suivies(cle):
    if not cle:
        return []
    ids = [a.boutique_id for a in AbonneLive.query.filter_by(cle=cle).all()]
    return Boutique.query.filter(Boutique.id.in_(ids or [0]), Boutique.active.is_(True)).order_by(Boutique.nom_boutique).all()


def rappels_a_envoyer(maintenant=None):
    """Envoie « le live commence dans 15 minutes » aux abonnés notifiés. Chaque live une seule fois,
    même si plusieurs serveurs tournent (la mise à jour du drapeau ne réussit qu'une fois)."""
    import notifications
    maintenant = maintenant or datetime.utcnow()
    envoyes = 0
    proches = Live.query.filter(Live.statut == 'prevu', Live.rappel_envoye.is_(False), Live.prevu_le.isnot(None),
                                Live.prevu_le <= maintenant + AVANT_RAPPEL, Live.prevu_le >= maintenant - timedelta(minutes=5)).all()
    for live in proches:
        pris = (db.session.query(Live).filter(Live.id == live.id, Live.rappel_envoye.is_(False))
                .update({'rappel_envoye': True}, synchronize_session=False))
        db.session.commit()
        if not pris:
            continue
        abonnes = AbonnementNouveautes.query.filter_by(boutique_id=live.boutique_id).all()
        if abonnes:
            minutes = max(1, int((live.prevu_le - maintenant).total_seconds() // 60))
            envoyes += notifications.envoyer_abonnes(
                abonnes, f'⏰ {live.boutique.nom_boutique} en live dans {minutes} min', live.titre,
                f'{URL_PUBLIQUE}/live/{live.code}', f'rappel-live-{live.id}', doux=False)
    return envoyes


_demarre = False


def demarrer_taches(app):
    """Petite tâche de fond (toutes les minutes) pour les rappels : seulement sur le serveur en ligne."""
    global _demarre
    if _demarre or not (os.environ.get('RENDER') or os.environ.get('LIVRAPLUS_TACHES') == '1'):
        return
    _demarre = True

    def boucle():
        while True:
            time.sleep(60)
            try:
                with app.app_context():
                    rappels_a_envoyer()
            except Exception as e:                  # jamais d'arrêt de l'application à cause d'un rappel
                print(f'Rappels des lives : {e}')
    threading.Thread(target=boucle, daemon=True, name='rappels-lives').start()
