import hmac
import os
import re
import time
from datetime import date, datetime
from functools import wraps

from flask import Blueprint, render_template, redirect, url_for, flash, request, session, current_app

import abonnement
import securite
from models import db, Administrateur, Boutique, Commande, Article, PaiementAbonnement
import messages_whatsapp as msg

admin_bp = Blueprint('admin', __name__)
ADMIN_INACTIVITE = 15 * 60

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('is_admin'):
            flash('Accès réservé à l\'administrateur', 'danger')
            return redirect(url_for('admin.admin_login'))
        # Déconnexion automatique après 15 minutes sans activité
        if time.time() - (session.get('admin_vu_a') or 0) > ADMIN_INACTIVITE:
            for cle in ('is_admin', 'admin_id', 'admin_recuperation', 'admin_vu_a'):
                session.pop(cle, None)
            flash('Session administrateur fermée après 15 minutes sans activité. Reconnectez-vous.', 'warning')
            return redirect(url_for('admin.admin_login'))
        session['admin_vu_a'] = time.time()
        return f(*args, **kwargs)
    return decorated_function

@admin_bp.route('/login', methods=['GET', 'POST'])
def admin_login():
    if session.get('is_admin'):
        return redirect(url_for('admin.admin_dashboard'))
    
    if request.method == 'POST':
        email = (request.form.get('email') or '').strip().lower()
        password = request.form.get('password') or ''
        attente = securite.bloque(request, 'admin')
        if attente:
            flash(f'Trop d\'essais incorrects. Réessayez dans {attente} minute(s).', 'danger')
            return render_template('admin/login.html'), 429

        compte = Administrateur.query.filter(db.func.lower(Administrateur.email) == email).first()
        valide = compte is not None and compte.verifier_mot_de_passe(password)
        # Secours (mot de passe oublié) : ADMIN_RECUPERATION=1 dans Render + ADMIN_EMAIL / ADMIN_PASSWORD
        cfg = current_app.config
        if not valide and os.environ.get('ADMIN_RECUPERATION') == '1' and email == cfg['ADMIN_EMAIL'].strip().lower() \
                and hmac.compare_digest(password.encode(), cfg['ADMIN_PASSWORD'].encode()):
            compte = Administrateur.query.first()
            valide = True
            if compte:
                session['admin_recuperation'] = True
        if valide:
            securite.succes(request, 'admin')
            session['is_admin'] = True
            session['admin_id'] = compte.id if compte else None
            session['admin_vu_a'] = time.time()
            session.permanent = True
            if compte:
                compte.derniere_connexion = datetime.utcnow()
                db.session.commit()
            flash('Connexion administrateur réussie', 'success')
            return redirect(url_for('admin.admin_dashboard'))
        else:
            securite.echec(request, 'admin')
            flash('Email ou mot de passe incorrect', 'danger')
    
    return render_template('admin/login.html')

@admin_bp.route('/logout')
def admin_logout():
    for cle in ('is_admin', 'admin_id', 'admin_recuperation'):
        session.pop(cle, None)
    flash('Déconnexion réussie', 'success')
    return redirect(url_for('admin.admin_login'))

@admin_bp.route('/dashboard')
@admin_required
def admin_dashboard():
    boutiques = Boutique.query.order_by(Boutique.date_inscription.desc()).all()
    mois = abonnement.cle_mois(date.today())
    fiches = []
    for b in boutiques:
        activites = [d for d in [b.derniere_activite] + [v.derniere_activite for v in b.vendeurs] if d]
        derniere_commande = (db.session.query(db.func.max(Commande.date_commande)).filter_by(boutique_id=b.id).scalar())
        fiches.append({
            'b': b, 'etat': abonnement.etat(b),
            'derniere_activite': max(activites) if activites else None,
            'derniere_commande': derniere_commande,
            'nb_commandes': Commande.query.filter_by(boutique_id=b.id).count(),
            'nb_articles': Article.query.filter_by(boutique_id=b.id, archive=False).count(),
            'equipe': len([v for v in b.vendeurs if v.actif]),
        })
    payantes = [f for f in fiches if f['etat']['exige']]
    paiements = PaiementAbonnement.query.order_by(PaiementAbonnement.created_at.desc()).limit(100).all()
    resume = {
        'total': len(boutiques), 'actives': sum(1 for b in boutiques if b.active),
        'a_jour': sum(1 for f in payantes if f['etat']['niveau'] == 'ok'),
        'en_attente': sum(1 for f in payantes if f['etat']['niveau'] in ('jaune', 'orange', 'rouge')),
        'bloquees': sum(1 for f in payantes if f['etat']['bloque']),
        'attendu': sum(f['etat']['prix'] for f in payantes),
        'encaisse_mois': sum(p.montant for p in paiements if p.statut == 'valide' and p.mois == mois),
    }
    return render_template('admin/dashboard.html', fiches=fiches, resume=resume, paiements=paiements,
                           fcfa=msg.fcfa, mois_libelle=abonnement.libelle_mois(mois),
                           premier_mois=abonnement.premier_mois_par_defaut(), modes=PaiementAbonnement.MODES)


@admin_bp.route('/abonnement/<int:boutique_id>', methods=['POST'])
@admin_required
def regler_abonnement(boutique_id):
    """Prix mensuel et premier mois facturé d'une boutique."""
    boutique = Boutique.query.get_or_404(boutique_id)
    try:
        prix = float((request.form.get('prix') or '0').replace(' ', '').replace(',', '.'))
    except ValueError:
        prix = -1
    debut = (request.form.get('debut') or '').strip()
    if prix < 0 or (debut and not re.fullmatch(r'20\d\d-(0[1-9]|1[0-2])', debut)):
        flash('Prix ou mois de début invalide', 'danger')
        return redirect(url_for('admin.admin_dashboard'))
    boutique.abonnement_prix = prix or None
    boutique.abonnement_debut = (debut or boutique.abonnement_debut or abonnement.premier_mois_par_defaut()) if prix else None
    db.session.commit()
    if prix:
        flash(f"{boutique.nom_boutique} : {msg.fcfa(prix)} par mois à partir de "
              f"{abonnement.libelle_mois(boutique.abonnement_debut)}", 'success')
    else:
        flash(f"{boutique.nom_boutique} : aucun abonnement à payer", 'success')
    return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/abonnement/<int:boutique_id>/encaisser', methods=['POST'])
@admin_required
def encaisser_abonnement(boutique_id):
    """L'administrateur enregistre lui-même un paiement reçu (espèces, dépôt vérifié…)."""
    boutique = Boutique.query.get_or_404(boutique_id)
    mode = request.form.get('mode') or 'especes'
    paiement, erreur = abonnement.enregistrer(boutique, mode, request.form.get('reference'), abonnement.date.today(),
                                              par='Administrateur LivraPlus')
    if erreur:
        flash(f'{boutique.nom_boutique} : {erreur}', 'danger')
    else:
        flash(f'{boutique.nom_boutique} : {paiement.mois_libelle} payé ({msg.fcfa(paiement.montant)})', 'success')
    return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/paiement/<int:paiement_id>/annuler', methods=['POST'])
@admin_required
def annuler_paiement(paiement_id):
    """Référence fausse ou dépôt non reçu : le mois redevient dû (et la charge disparaît de la caisse)."""
    paiement = PaiementAbonnement.query.get_or_404(paiement_id)
    abonnement.annuler(paiement)
    flash(f'Paiement de {paiement.boutique.nom_boutique} ({paiement.mois_libelle}) annulé', 'warning')
    return redirect(url_for('admin.admin_dashboard'))

@admin_bp.route('/activer/<int:boutique_id>', methods=['POST'])
@admin_required
def activer_boutique(boutique_id):
    boutique = Boutique.query.get_or_404(boutique_id)
    boutique.active = True
    db.session.commit()
    flash(f'La boutique "{boutique.nom_boutique}" a été activée', 'success')
    return redirect(url_for('admin.admin_dashboard'))

@admin_bp.route('/desactiver/<int:boutique_id>', methods=['POST'])
@admin_required
def desactiver_boutique(boutique_id):
    boutique = Boutique.query.get_or_404(boutique_id)
    boutique.active = False
    db.session.commit()
    flash(f'La boutique "{boutique.nom_boutique}" a été désactivée', 'warning')
    return redirect(url_for('admin.admin_dashboard'))

@admin_bp.route('/reinitialiser_mdp/<int:boutique_id>', methods=['GET', 'POST'])
@admin_required
def reinitialiser_mdp(boutique_id):
    boutique = Boutique.query.get_or_404(boutique_id)
    
    if request.method == 'POST':
        nouveau_mdp = request.form.get('nouveau_mdp')
        if nouveau_mdp and len(nouveau_mdp) >= 8:
            boutique.set_mot_de_passe(nouveau_mdp)
            db.session.commit()
            flash(f'Mot de passe réinitialisé pour {boutique.nom_boutique}', 'success')
            return redirect(url_for('admin.admin_dashboard'))
        else:
            flash('Le mot de passe doit contenir au moins 8 caractères', 'danger')
    
    return render_template('admin/reinitialiser_mdp.html', boutique=boutique)

@admin_bp.route('/supprimer/<int:boutique_id>', methods=['POST'])
@admin_required
def supprimer_boutique(boutique_id):
    boutique = Boutique.query.get_or_404(boutique_id)
    db.session.delete(boutique)  # supprime aussi articles, photos, vendeurs et commandes
    db.session.commit()
    flash(f'La boutique "{boutique.nom_boutique}" a été supprimée', 'danger')
    return redirect(url_for('admin.admin_dashboard'))

MDP_FORT = re.compile(r'^(?=.*[a-z])(?=.*[A-Z])(?=.*\d)(?=.*[^A-Za-z\d]).{8,}$')


@admin_bp.route('/import-maboutik', methods=['GET', 'POST'])
@admin_required
def import_maboutik():
    """Importer une boutique de Ma Boutik (fichier exporté) : aperçu, puis confirmation."""
    import import_maboutik as imp
    boutiques = Boutique.query.order_by(Boutique.nom_boutique).all()
    if request.method == 'GET':
        return render_template('admin/import_maboutik.html', boutiques=boutiques, apercu=None)
    fichier = request.files.get('fichier')
    texte = fichier.read().decode('utf-8-sig', errors='replace') if fichier and fichier.filename else (request.form.get('donnees') or '')
    donnees, erreur = imp.lire(texte)
    boutique = db.session.get(Boutique, request.form.get('boutique_id', type=int) or 0)
    if erreur or not boutique:
        flash(erreur or 'Choisissez la boutique LivraPlus qui reçoit les données.', 'danger')
        return redirect(url_for('admin.import_maboutik'))
    if not request.form.get('confirmer'):
        return render_template('admin/import_maboutik.html', boutiques=boutiques, apercu=imp.apercu(donnees, boutique),
                               boutique=boutique, donnees=texte)
    bilan = imp.importer(donnees, boutique)
    flash(f"Import terminé dans « {boutique.nom_boutique} » : {bilan['articles']} articles créés ({bilan['pieces']} pièces en stock), "
          f"{bilan['deja']} déjà présents, {bilan['creances']} créances reprises ({msg.fcfa(bilan['total_creances'])}).", 'success')
    return redirect(url_for('admin.admin_dashboard'))


@admin_bp.route('/video', methods=['GET', 'POST'])
@admin_required
def serveur_video():
    """Brancher notre serveur vidéo (LiveKit Cloud) : on colle les 3 informations du projet."""
    import livestream
    if request.method == 'POST':
        if request.form.get('debrancher'):
            livestream.debrancher()
            flash('Serveur vidéo débranché : les lives repassent par les liens YouTube / Facebook / TikTok.', 'warning')
        else:
            erreur = livestream.enregistrer_config(request.form.get('url'), request.form.get('cle'), request.form.get('secret'))
            flash(erreur or 'Serveur vidéo branché : les boutiques peuvent filmer leurs lives dans LivraLive.', 'danger' if erreur else 'success')
        return redirect(url_for('admin.serveur_video'))
    return render_template('admin/serveur_video.html', config=livestream.config())


@admin_bp.route('/compte', methods=['GET', 'POST'])
@admin_required
def compte_admin():
    """Changer l'email et le mot de passe de l'administrateur (enregistrés dans Neon)."""
    compte = db.session.get(Administrateur, session.get('admin_id') or 0) or Administrateur.query.first()
    if request.method == 'POST':
        actuel = request.form.get('mot_de_passe_actuel') or ''
        email = (request.form.get('email') or '').strip().lower()
        nouveau = request.form.get('nouveau_mot_de_passe') or ''
        confirmation = request.form.get('confirmation') or ''
        if not session.get('admin_recuperation') and not compte.verifier_mot_de_passe(actuel):
            flash('Mot de passe actuel incorrect', 'danger')
        elif not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email):
            flash('Email invalide', 'danger')
        elif nouveau and not MDP_FORT.match(nouveau):
            flash('Nouveau mot de passe trop faible : au moins 8 caractères, une majuscule, une minuscule, '
                  'un chiffre et un symbole', 'danger')
        elif nouveau != confirmation:
            flash('La confirmation ne correspond pas au nouveau mot de passe', 'danger')
        else:
            compte.email = email
            if nouveau:
                compte.set_mot_de_passe(nouveau)
            db.session.commit()
            session.pop('admin_recuperation', None)
            flash('Identifiants administrateur mis à jour' + (' (nouveau mot de passe enregistré)' if nouveau else ''), 'success')
            return redirect(url_for('admin.compte_admin'))
    return render_template('admin/compte.html', compte=compte, recuperation=session.get('admin_recuperation'))
