"""Confiance des clients : avis après livraison (note sur 5) et vérification d'identité des vendeurs."""
from datetime import datetime

from models import db, Avis, Boutique, Commande, VerificationIdentite


# ---------- Avis ----------
def avis_possible(commande):
    return commande.statut in ('livree', 'retournee') and not Avis.query.filter_by(commande_id=commande.id).first()


def laisser_avis(commande, note, texte=''):
    """Avis du client sur une commande livrée (un seul). Renvoie (avis, None) ou (None, erreur)."""
    if commande.statut not in ('livree', 'retournee'):
        return None, 'Vous pourrez donner votre avis une fois la commande livrée.'
    if Avis.query.filter_by(commande_id=commande.id).first():
        return None, 'Vous avez déjà donné votre avis sur cette commande. Merci !'
    try:
        note = int(note)
    except (TypeError, ValueError):
        note = 0
    if not 1 <= note <= 5:
        return None, 'Choisissez une note de 1 à 5 étoiles.'
    import moderation
    texte = ' '.join((texte or '').split())[:600]
    if texte and moderation.commentaire_refuse(texte):
        return None, 'Votre avis contient des mots ou des liens qui ne respectent pas les règles.'
    a = Avis(commande_id=commande.id, boutique_id=commande.boutique_id, note=note, texte=texte or None,
             nom=(commande.client_nom or 'Client').split()[0][:40])
    db.session.add(a)
    db.session.commit()
    return a, None


def note_boutique(boutique_id):
    """(moyenne sur 5 arrondie à 0,1, nombre d'avis visibles) ou (None, 0)."""
    moy, n = (db.session.query(db.func.avg(Avis.note), db.func.count(Avis.id))
              .filter(Avis.boutique_id == boutique_id, Avis.masque.is_(False)).one())
    return (round(float(moy), 1) if moy else None), int(n or 0)


def avis_visibles(boutique_id, limite=20):
    return (Avis.query.filter_by(boutique_id=boutique_id, masque=False).order_by(Avis.date.desc()).limit(limite).all())


def repondre(avis, texte):
    avis.reponse = ' '.join((texte or '').split())[:600] or None
    avis.reponse_le = datetime.utcnow() if avis.reponse else None
    db.session.commit()


# ---------- Vérification d'identité ----------
def demande_en_cours(boutique):
    return (VerificationIdentite.query.filter_by(boutique_id=boutique.id)
            .order_by(VerificationIdentite.date.desc()).first())


def demander_verification(boutique, nom_complet, piece, selfie):
    """piece / selfie : (octets, mime) déjà lus. Renvoie (demande, None) ou (None, erreur)."""
    nom_complet = ' '.join((nom_complet or '').split())[:120]
    if len(nom_complet) < 4:
        return None, 'Indiquez le nom complet écrit sur la pièce d’identité.'
    if not piece or not selfie:
        return None, 'Ajoutez la photo de la pièce d’identité et une photo de vous (selfie).'
    d = demande_en_cours(boutique)
    if d and d.statut == 'en_attente':
        return None, 'Votre demande est déjà en cours de vérification.'
    v = VerificationIdentite(boutique_id=boutique.id, nom_complet=nom_complet, piece=piece[0], piece_mime=piece[1],
                             selfie=selfie[0], selfie_mime=selfie[1], statut='en_attente')
    db.session.add(v)
    db.session.commit()
    return v, None


def decider_verification(v, valider, par=None, motif=None, certifier=False):
    v.statut = 'validee' if valider else 'refusee'
    v.motif = (motif or '').strip()[:300] or None
    v.traite_par, v.traite_le = (par or '')[:120] or None, datetime.utcnow()
    b = db.session.get(Boutique, v.boutique_id)
    b.identite_verifiee = bool(valider)
    if valider and certifier:
        b.certification = 'oui'
    db.session.commit()
