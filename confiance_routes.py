"""Pages : avis des clients (boutique), vérification d'identité (boutique et modération), masquer un avis."""
from flask import Response, abort, flash, redirect, render_template, request, url_for
from flask_login import login_required

import abonnement
import confiance
from boutique_routes import (boutique_bp, boutique_connectee, gestion_requise, GESTION, GERANT_SEUL, GESTION_ABONNEMENTS,
                             admin_connecte)
from models import db, Avis, VerificationIdentite

GESTION.add('avis_repondre')
GERANT_SEUL.add('verification_identite')
GESTION_ABONNEMENTS.update({'moderation_verif_fichier', 'moderation_verif_decider', 'moderation_avis_masquer'})


def _moderateur():
    if admin_connecte():
        return 'Administrateur LivraPlus'
    b = boutique_connectee()
    return f'{b.nom_boutique} (modération)' if b else 'Modération'


@boutique_bp.route('/avis')
@login_required
def avis_clients():
    b = boutique_connectee()
    moyenne, n = confiance.note_boutique(b.id)
    liste = Avis.query.filter_by(boutique_id=b.id).order_by(Avis.date.desc()).limit(200).all()
    return render_template('boutique/avis.html', liste=liste, moyenne=moyenne, n=n)


@boutique_bp.route('/avis/<int:avis_id>/repondre', methods=['POST'])
@login_required
def avis_repondre(avis_id):
    a = Avis.query.filter_by(id=avis_id, boutique_id=boutique_connectee().id).first_or_404()
    confiance.repondre(a, request.form.get('reponse'))
    flash('Réponse enregistrée', 'success')
    return redirect(url_for('boutique.avis_clients'))


@boutique_bp.route('/verification', methods=['GET', 'POST'])
@login_required
def verification_identite():
    b = boutique_connectee()
    if request.method == 'POST':
        piece, e1 = abonnement.lire_preuve(request.files.get('piece'))
        selfie, e2 = abonnement.lire_preuve(request.files.get('selfie'))
        erreur = e1 or e2
        if not erreur and selfie and selfie[1] == 'application/pdf':
            erreur = 'Le selfie doit être une photo.'
        if not erreur:
            _, erreur = confiance.demander_verification(b, request.form.get('nom_complet'), piece, selfie)
        flash(erreur or 'Demande envoyée : la vérification prend en général 1 à 2 jours.', 'danger' if erreur else 'success')
        return redirect(url_for('boutique.verification_identite'))
    return render_template('boutique/verification.html', b=b, demande=confiance.demande_en_cours(b))


@boutique_bp.route('/moderation/verification/<int:verif_id>/<quoi>')
@gestion_requise
def moderation_verif_fichier(verif_id, quoi):
    v = db.session.get(VerificationIdentite, verif_id) or abort(404)
    if quoi not in ('piece', 'selfie'):
        abort(404)
    r = Response(getattr(v, quoi), mimetype=getattr(v, quoi + '_mime'))
    r.headers['Cache-Control'] = 'private, no-store'
    r.headers['X-Content-Type-Options'] = 'nosniff'
    return r


@boutique_bp.route('/moderation/verification/<int:verif_id>/decider', methods=['POST'])
@gestion_requise
def moderation_verif_decider(verif_id):
    v = db.session.get(VerificationIdentite, verif_id) or abort(404)
    valider = request.form.get('decision') == 'valider'
    confiance.decider_verification(v, valider, _moderateur(), request.form.get('motif'), certifier=bool(request.form.get('certifier')))
    flash('Identité ' + ('vérifiée ✓' if valider else 'refusée'), 'success' if valider else 'warning')
    return redirect(url_for('boutique.moderation_boutique', boutique_id=v.boutique_id))


@boutique_bp.route('/moderation/avis/<int:avis_id>/masquer', methods=['POST'])
@gestion_requise
def moderation_avis_masquer(avis_id):
    a = db.session.get(Avis, avis_id) or abort(404)
    a.masque = not a.masque
    db.session.commit()
    flash('Avis ' + ('masqué' if a.masque else 'de nouveau visible'), 'success')
    return redirect(url_for('boutique.moderation_boutique', boutique_id=a.boutique_id))
