"""Pages « Confiance et sécurité » : règles (publiques et à accepter), signalements des clients, console de
modération (administrateur + boutique gestionnaire), sanctions et contestations côté boutique."""
from datetime import datetime, timedelta

from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import login_required

import abonnement
import moderation
from boutique_routes import (boutique_bp, boutique_connectee, qui, gestion_requise, GESTION_ABONNEMENTS, GERANT_SEUL,
                             admin_connecte)
from live_routes import live_bp, _cle_spectateur, _live_public
from models import db, AbonneLive, Avis, Boutique, Commande, Live, LiveMessage, Sanction, Signalement, VerificationIdentite

CONSOLE = {'moderation_console', 'moderation_boutique', 'moderation_sanctionner', 'moderation_lever', 'moderation_rejeter',
           'moderation_contestation', 'moderation_certifier', 'moderation_couper_live', 'moderation_sponsoriser',
           'moderation_stats'}
GESTION_ABONNEMENTS.update(CONSOLE)
GERANT_SEUL.update({'accepter_regles', 'contester_sanction'})


def _moderateur():
    if admin_connecte():
        return 'Administrateur LivraPlus'
    b = boutique_connectee()
    return f'{b.nom_boutique} (modération)' if b else 'Modération'


# ==================== PUBLIC : règles et signalements ====================

@live_bp.route('/regles')
def regles_publiques():
    b = Boutique.query.filter_by(lien_public=request.args.get('boutique')).first() if request.args.get('boutique') else None
    return render_template('live/regles.html', regles=moderation.REGLES, motifs=moderation.MOTIFS, sanctions=moderation.TYPES_SANCTION,
                           boutique=b, version=moderation.REGLES_VERSION)


@live_bp.route('/signaler', methods=['POST'])
def signaler_boutique():
    """Signaler une boutique (depuis son catalogue ou la page des règles)."""
    b = Boutique.query.filter_by(lien_public=request.form.get('boutique')).first()
    if not b:
        abort(404)
    s, erreur = moderation.signaler('boutique', b, request.form.get('motif'), request.form.get('details'),
                                    cle=_cle_spectateur(), contact=request.form.get('contact'))
    flash(erreur or 'Merci : votre signalement a été envoyé. Il sera vérifié rapidement.', 'danger' if erreur else 'success')
    return redirect(url_for('live.regles_publiques', boutique=b.lien_public, envoye=0 if erreur else 1))


@live_bp.route('/<code>/signaler', methods=['POST'])
def signaler_live(code):
    live = _live_public(code)
    if not live:
        abort(404)
    d = request.get_json(silent=True) or request.form
    message = None
    if d.get('message_id'):
        message = LiveMessage.query.filter_by(id=int(d.get('message_id') or 0), live_id=live.id).first()
    s, erreur = moderation.signaler('message' if message else 'live', live.boutique, d.get('motif'), d.get('details'),
                                    cle=_cle_spectateur(), live=live, message=message)
    return jsonify(success=not erreur, message=erreur or 'Merci, votre signalement a été envoyé.'), (400 if erreur else 200)


# ==================== BOUTIQUE : règles, sanctions, contestation ====================

@boutique_bp.route('/regles')
@login_required
def regles_page():
    b = boutique_connectee()
    return render_template('boutique/regles.html', regles=moderation.REGLES, a_jour=moderation.regles_a_jour(b), b=b,
                           sanctions=moderation.TYPES_SANCTION, suite=request.args.get('suite'))


@boutique_bp.route('/regles/accepter', methods=['POST'])
@login_required
def accepter_regles():
    if not request.form.get('accepte') or not request.form.get('majeur'):
        flash('Cochez les deux cases pour accepter les règles.', 'danger')
        return redirect(url_for('boutique.regles_page', suite=request.form.get('suite')))
    moderation.accepter_regles(boutique_connectee())
    flash('Merci : vous avez accepté les règles de la communauté.', 'success')
    suite = request.form.get('suite') or ''
    return redirect(suite if suite.startswith('/boutique/') else url_for('boutique.dashboard'))


@boutique_bp.route('/sanctions')
@login_required
def mes_sanctions():
    b = boutique_connectee()
    liste = Sanction.query.filter_by(boutique_id=b.id).order_by(Sanction.debut.desc()).all()
    return render_template('boutique/mes_sanctions.html', liste=liste, types=moderation.TYPES_SANCTION, motifs=moderation.MOTIFS,
                           points=moderation.points(b), bloque=moderation.compte_bloque(b), maintenant=datetime.utcnow(),
                           delai=moderation.DELAI_CONTESTATION)


@boutique_bp.route('/sanctions/<int:sanction_id>/contester', methods=['POST'])
@login_required
def contester_sanction(sanction_id):
    s = Sanction.query.filter_by(id=sanction_id, boutique_id=boutique_connectee().id).first_or_404()
    erreur = moderation.contester(s, request.form.get('texte'))
    flash(erreur or 'Contestation envoyée : la modération va la vérifier.', 'danger' if erreur else 'success')
    return redirect(url_for('boutique.mes_sanctions'))


# ==================== CONSOLE DE MODÉRATION ====================

@boutique_bp.route('/moderation')
@gestion_requise
def moderation_console():
    ouverts = Signalement.query.filter_by(statut='ouvert').order_by(Signalement.date.desc()).limit(200).all()
    lives_en_revue = Live.query.filter_by(en_revue=True).all()
    contestations = Sanction.query.filter_by(appel_statut='en_attente').order_by(Sanction.appel_le).all()
    maintenant = datetime.utcnow()
    en_cours = (Sanction.query.filter(Sanction.levee.is_(False), Sanction.type != 'avertissement',
                                      db.or_(Sanction.fin.is_(None), Sanction.fin > maintenant))
                .order_by(Sanction.debut.desc()).all())
    en_direct = Live.query.filter_by(statut='en_direct').order_by(Live.debut.desc()).all()
    verifs = VerificationIdentite.query.filter_by(statut='en_attente').order_by(VerificationIdentite.date).all()
    return render_template('boutique/moderation.html', ouverts=ouverts, verifs=verifs, now_utc=datetime.utcnow(), lives_en_revue=lives_en_revue, contestations=contestations,
                           en_cours=en_cours, en_direct=en_direct, motifs=moderation.MOTIFS, types=moderation.TYPES_SANCTION,
                           boutiques=Boutique.query.order_by(Boutique.nom_boutique).all(),
                           messages={m.id: m for m in LiveMessage.query.filter(LiveMessage.id.in_(
                               [s.message_id for s in ouverts if s.message_id] or [0])).all()},
                           lives={l.id: l for l in Live.query.filter(Live.id.in_([s.live_id for s in ouverts if s.live_id] or [0])).all()})


@boutique_bp.route('/moderation/boutique/<int:boutique_id>')
@gestion_requise
def moderation_boutique(boutique_id):
    b = db.session.get(Boutique, boutique_id) or abort(404)
    signalement = db.session.get(Signalement, request.args.get('signalement', type=int) or 0)
    reco_type, reco_jours = moderation.recommandation(b, signalement.motif if signalement else None)
    return render_template('boutique/moderation_boutique.html', b=b, signalement=signalement,
                           sanctions=b.sanctions.order_by(Sanction.debut.desc()).all(),
                           signalements=b.signalements.order_by(Signalement.date.desc()).limit(100).all(),
                           points=moderation.points(b), reco_type=reco_type, reco_jours=reco_jours,
                           types=moderation.TYPES_SANCTION, motifs=moderation.MOTIFS, maintenant=datetime.utcnow(),
                           certifications=moderation.CERTIFICATIONS, est_certifiee=abonnement.certifie(b),
                           lives_=b.lives.order_by(Live.created_at.desc()).limit(10).all(),
                           verifs=b.verifications.order_by(VerificationIdentite.date.desc()).limit(5).all(),
                           avis=Avis.query.filter_by(boutique_id=b.id).order_by(Avis.date.desc()).limit(30).all())


@boutique_bp.route('/moderation/boutique/<int:boutique_id>/sanctionner', methods=['POST'])
@gestion_requise
def moderation_sanctionner(boutique_id):
    b = db.session.get(Boutique, boutique_id) or abort(404)
    if abonnement.est_gestionnaire(b) and not admin_connecte():
        abort(403)
    f = request.form
    signalement = db.session.get(Signalement, f.get('signalement_id', type=int) or 0)
    type_ = f.get('type')
    if type_ not in moderation.TYPES_SANCTION:
        flash('Choisissez une sanction', 'danger')
        return redirect(url_for('boutique.moderation_boutique', boutique_id=b.id))
    jours = f.get('jours', type=int) if f.get('duree') != 'indefini' else None
    if type_ in ('live_suspendu', 'compte_suspendu') and f.get('duree') != 'indefini' and not (jours and 0 < jours <= 3650):
        flash('Indiquez la durée en jours', 'danger')
        return redirect(url_for('boutique.moderation_boutique', boutique_id=b.id))
    s = moderation.sanctionner(b, type_, f.get('motif'), f.get('details'), jours=jours, par=_moderateur(), signalement=signalement)
    for autre in Signalement.query.filter_by(boutique_id=b.id, statut='ouvert').filter(Signalement.id.in_(
            [int(x) for x in f.getlist('aussi') if x.isdigit()] or [0])).all():
        autre.statut, autre.decision, autre.traite_le = 'traite', s.type, datetime.utcnow()
    db.session.commit()
    flash(f"{b.nom_boutique} : {moderation.TYPES_SANCTION[type_]}" + (f" ({jours} jours)" if jours and type_ != 'avertissement' else ''), 'success')
    return redirect(url_for('boutique.moderation_boutique', boutique_id=b.id))


@boutique_bp.route('/moderation/sanction/<int:sanction_id>/lever', methods=['POST'])
@gestion_requise
def moderation_lever(sanction_id):
    s = db.session.get(Sanction, sanction_id) or abort(404)
    moderation.lever(s, _moderateur(), request.form.get('raison'))
    flash('Sanction levée : la boutique retrouve ses accès.', 'success')
    return redirect(url_for('boutique.moderation_boutique', boutique_id=s.boutique_id))


@boutique_bp.route('/moderation/signalement/<int:signalement_id>/rejeter', methods=['POST'])
@gestion_requise
def moderation_rejeter(signalement_id):
    s = db.session.get(Signalement, signalement_id) or abort(404)
    moderation.rejeter(s, _moderateur())
    flash('Signalement classé : aucune infraction.', 'success')
    return redirect(request.referrer or url_for('boutique.moderation_console'))


@boutique_bp.route('/moderation/sanction/<int:sanction_id>/contestation', methods=['POST'])
@gestion_requise
def moderation_contestation(sanction_id):
    s = db.session.get(Sanction, sanction_id) or abort(404)
    moderation.decider_contestation(s, request.form.get('decision') == 'accepter', _moderateur(), request.form.get('reponse'))
    flash('Contestation ' + ('acceptée : sanction levée.' if request.form.get('decision') == 'accepter' else 'refusée.'), 'success')
    return redirect(url_for('boutique.moderation_console'))


@boutique_bp.route('/moderation/boutique/<int:boutique_id>/certification', methods=['POST'])
@gestion_requise
def moderation_certifier(boutique_id):
    b = db.session.get(Boutique, boutique_id) or abort(404)
    moderation.certifier(b, request.form.get('certification'))
    flash(f"{b.nom_boutique} : certification « {moderation.CERTIFICATIONS.get(b.certification or '', '')} »", 'success')
    return redirect(url_for('boutique.moderation_boutique', boutique_id=b.id))


@boutique_bp.route('/moderation/live/<int:live_id>/sponsoriser', methods=['POST'])
@gestion_requise
def moderation_sponsoriser(live_id):
    """Mettre un live en tête du fil LivraLive pendant X jours (0 = retirer)."""
    live = db.session.get(Live, live_id) or abort(404)
    jours = request.form.get('jours', type=int) or 0
    live.sponsorise_jusqua = datetime.utcnow() + timedelta(days=min(jours, 90)) if jours > 0 else None
    db.session.commit()
    flash(f'« {live.titre} » sponsorisé {jours} jour(s)' if jours > 0 else 'Sponsoring retiré', 'success')
    return redirect(request.referrer or url_for('boutique.moderation_console'))


@boutique_bp.route('/moderation/stats')
@gestion_requise
def moderation_stats():
    """Statistiques de la plateforme LivraLive sur une période."""
    jours = request.args.get('jours', type=int) or 30
    jours = jours if jours in (1, 7, 30, 90, 365) else 30
    depuis = datetime.utcnow() - timedelta(days=jours)
    lives_p = Live.query.filter(Live.created_at >= depuis).all()
    ids = [l.id for l in lives_p] or [0]
    cmds = Commande.query.filter(Commande.live_id.in_(ids), Commande.statut != 'annulee').all()
    par_boutique = {}
    for c in cmds:
        x = par_boutique.setdefault(c.boutique_id, {'montant': 0, 'commandes': 0})
        x['montant'] += c.total or 0
        x['commandes'] += 1
    noms = {b.id: b.nom_boutique for b in Boutique.query.filter(Boutique.id.in_(list(par_boutique) or [0])).all()}
    top = sorted(([noms.get(k, '?'), v['commandes'], v['montant']] for k, v in par_boutique.items()), key=lambda x: -x[2])[:10]
    ventes_live = {}
    for c in cmds:
        ventes_live[c.live_id] = ventes_live.get(c.live_id, 0) + (c.total or 0)
    top_lives = sorted(lives_p, key=lambda l: -(ventes_live.get(l.id, 0)))[:10]
    chiffres = {
        'lives': len(lives_p), 'diffuses': sum(1 for l in lives_p if l.debut),
        'boutiques': len({l.boutique_id for l in lives_p}),
        'spectateurs': sum(l.spectateurs_max or 0 for l in lives_p), 'coeurs': sum(l.coeurs or 0 for l in lives_p),
        'commentaires': LiveMessage.query.filter(LiveMessage.live_id.in_(ids), LiveMessage.de_boutique.is_(False)).count(),
        'commandes': len(cmds), 'montant': sum(c.total or 0 for c in cmds),
        'abonnes': AbonneLive.query.filter(AbonneLive.created_at >= depuis).count(),
        'signalements': Signalement.query.filter(Signalement.date >= depuis).count(),
        'sanctions': Sanction.query.filter(Sanction.debut >= depuis).count(),
    }
    return render_template('boutique/moderation_stats.html', jours=jours, c=chiffres, top=top, top_lives=top_lives,
                           ventes_live=ventes_live)


@boutique_bp.route('/moderation/live/<int:live_id>/couper', methods=['POST'])
@gestion_requise
def moderation_couper_live(live_id):
    live = db.session.get(Live, live_id) or abort(404)
    live.statut, live.fin, live.interrompu = 'termine', datetime.utcnow(), True
    db.session.commit()
    flash(f'Live « {live.titre} » coupé.', 'warning')
    return redirect(request.referrer or url_for('boutique.moderation_console'))
