import csv
import io
import json
import re
import time
from datetime import datetime, timedelta
from urllib.parse import quote

from flask import Blueprint, Response, render_template, redirect, url_for, flash, request, session, jsonify, current_app, abort
from flask_login import login_user, logout_user, login_required, current_user

import abonnement
import modules_boutique
import caisse
import discussions
import notifications
import nouveautes
import demandes
import videos
import comptoir
import creances
import demandes_gerant
import appro
import suivi_gps
import stats_avancees
import promos
import securite
import messages_whatsapp as msg
import stock
import webauthn_service
from models import (db, Boutique, Vendeur, EspaceVendeur, Article, Commande, CleBiometrique, Livreur, Zone, CodePromo,
                    MouvementStock, MouvementCaisse, Retour, nouveau_code_lien, enregistrer_avec_numero, PaiementCreance, PaiementAbonnement)
from utils import enregistrer_photo, enregistrer_photos, supprimer_photo_stockee, TAILLE_LOGO_PX
from zones_modele import ZONES_LOME
from zones_detection import zone_pour_adresse, index_quartiers
from creneaux import creneaux_disponibles, lire_creneau, AUTRE as CRENEAU_AUTRE

boutique_bp = Blueprint('boutique', __name__)

# Pages réservées selon le rôle (le gérant a accès à tout). Tout ce qui n'est pas
# listé ici est ouvert à tous les membres de l'équipe : commandes, clients, impression…
GERANT_SEUL = {
    'synchro_page', 'synchro_cle',
    'profil', 'gerer_logo', 'vendeurs', 'ajouter_vendeur', 'desactiver_vendeur', 'modifier_vendeur',
    'regenerer_lien', 'modifier_whatsapp', 'biometrie_inscription_options', 'biometrie_inscription_verifier',
    'biometrie_retirer',
}
CAISSE = {'traiter_demande_gerant', 'annuler_vente', 'valider_paiement_creance', 'refuser_paiement_creance', 'page_caisse', 'caisse_pdf', 'caisse_versement', 'caisse_paiement_livreur', 'caisse_mouvement', 'caisse_supprimer',
          'payer_frais_commande', 'versement_commande', 'changer_mode_frais',
          'abonnement_payer'}
GESTION = {
    'inventaire', 'entree_stock', 'mouvements_stock', 'ajouter_article', 'modifier_article', 'supprimer_photo',
    'photo_principale', 'archiver_article', 'restaurer_article', 'articles_archives', 'livreurs', 'basculer_livreur', 'modifier_livreur',
    'ajouter_zone', 'modifier_zone', 'zones_modele', 'envoyer_espace_livreur', 'nouveau_lien_livreur',
    'statistiques', 'historique', 'message_statut', 'historique_csv', 'historique_pdf', 'retour_commande', 'codes_promo', 'modifier_code_promo', 'regler_fidelite',
    'annoncer_article', 'annoncer_nouveautes', 'envoyer_video', 'code_barre_nouveau', 'etiquettes', 'etiquettes_codes',
    'approvisionnement', 'approvisionner', 'payer_approvisionnement', 'basculer_en_ligne',
}
# Module « Ma Boutique » : réservé aux abonnements à partir de 10 000 FCFA (voir abonnement.module_boutique)
MODULE_BOUTIQUE = {
    'vendre', 'vendre_valider', 'ticket_vente', 'ventes_jour', 'annuler_vente', 'code_barre_nouveau',
    'page_creances', 'payer_creance', 'valider_paiement_creance', 'refuser_paiement_creance',
    'validations', 'demander_charge', 'demander_annulation', 'traiter_demande_gerant',
    'etiquettes', 'etiquettes_codes', 'approvisionnement', 'approvisionner', 'payer_approvisionnement',
}
ROLES_AUTORISES = {'vendeur': set(), 'caissier': CAISSE, 'gestionnaire': CAISSE | GESTION}


# Gestion des abonnements de toutes les boutiques : gérant de la boutique gestionnaire (L'UNIK) seulement
GESTION_ABONNEMENTS = {'gestion_abonnements', 'gestion_formule', 'gestion_activer', 'gestion_encaisser', 'gestion_annuler_paiement',
                       'gestion_formules_creer', 'gestion_formules_modifier', 'gestion_formules_supprimer', 'gestion_verifier_paiement',
                       'gestion_modules'}


ADMIN_INACTIVITE = 15 * 60


def admin_connecte():
    """L'administrateur LivraPlus (le concepteur) est connecté : il a la main sur la gestion des abonnements."""
    return bool(session.get('is_admin')) and time.time() - (session.get('admin_vu_a') or 0) <= ADMIN_INACTIVITE


def gestion_requise(f):
    """Pages de gestion des abonnements : gérant de la boutique gestionnaire (L'UNIK) ou administrateur LivraPlus."""
    from functools import wraps

    @wraps(f)
    def verifie(*args, **kwargs):
        if admin_connecte():
            session['admin_vu_a'] = time.time()
            return f(*args, **kwargs)
        if not current_user.is_authenticated:
            return redirect(url_for('boutique.connexion', next=request.path))
        if not peut(request.endpoint):
            flash("Cette page est réservée à la gestion des abonnements.", 'warning')
            return redirect(url_for('boutique.dashboard'))
        return f(*args, **kwargs)
    return verifie


def login_ou_admin(f):
    """Connecté (boutique ou équipe) ou administrateur LivraPlus."""
    from functools import wraps

    @wraps(f)
    def verifie(*args, **kwargs):
        if admin_connecte() or current_user.is_authenticated:
            return f(*args, **kwargs)
        return redirect(url_for('boutique.connexion', next=request.path))
    return verifie


def peut(endpoint):
    """L'utilisateur connecté peut-il ouvrir cette page ? (utilisé aussi pour masquer les liens)"""
    nom = endpoint.split('.')[-1]
    if nom in GESTION_ABONNEMENTS:
        if admin_connecte():
            return True
        return (current_user.is_authenticated and not getattr(current_user, 'est_vendeur', False)
                and abonnement.est_gestionnaire(boutique_connectee()))
    if nom in MODULE_BOUTIQUE and current_user.is_authenticated and not abonnement.module_boutique(boutique_connectee()):
        return False                   # formule sans vente au comptoir : liens masqués
    if current_user.is_authenticated and not modules_boutique.autorise(boutique_connectee(), nom):
        return False                   # module désactivé pour cette boutique : liens masqués
    if not getattr(current_user, 'est_vendeur', False):
        return True
    if nom in GERANT_SEUL:
        return False
    if nom in CAISSE or nom in GESTION:
        return nom in ROLES_AUTORISES.get(current_user.role, set())
    return True


def qui():
    return getattr(current_user, 'nom_utilisateur', None)


# Compte suspendu ou banni par la modération : seules ces pages restent ouvertes
OUVERT_SI_SANCTION = {'mes_sanctions', 'contester_sanction', 'regles_page', 'logout', 'changer_mot_de_passe'}

# Abonnement non payé après le 7 : seules ces pages restent ouvertes
OUVERT_SI_BLOQUE = {'dashboard', 'logout', 'abonnement_page', 'abonnement_payer', 'recu_abonnement', 'preuve_abonnement', 'changer_mot_de_passe', 'api_nouvelles',
                    'alertes_abonner', 'alertes_tester'}


def boutique_connectee():
    """La boutique de l'utilisateur connecté (gérant ou membre de l'équipe)."""
    if not current_user.is_authenticated or not hasattr(current_user, 'nom_boutique'):
        return None
    return current_user.vendeur.boutique if getattr(current_user, 'est_vendeur', False) else current_user


# Appels faits tout seuls par la page (rafraîchissements) : ils ne comptent pas comme une activité
ARRIERE_PLAN = {'api_nouvelles', 'api_trajet_commande', 'api_livreurs_en_route', 'api_discussion_messages',
                'api_discussions_non_lus'}
DUREES_DECONNEXION = [(10, '10 minutes'), (15, '15 minutes (conseillé)'), (30, '30 minutes'), (60, '1 heure'), (0, 'Jamais (déconseillé)')]


def ouvrir_session():
    """Après une connexion réussie : la session survit à la fermeture de l'application,
    mais se ferme après quelques minutes sans activité."""
    session.permanent = True
    session['vu_a'] = time.time()


def page_apres_connexion():
    """Après une déconnexion pour inactivité : on revient sur la page où l'on était."""
    page = session.pop('apres_connexion', None)
    if page and page.startswith('/boutique/') and not page.startswith('/boutique/log'):
        return page
    # Le vendeur arrive directement sur la caisse (comme dans Ma Boutik) ; le gérant sur son tableau de bord
    if getattr(current_user, 'est_vendeur', False) and getattr(current_user, 'role', None) == 'vendeur' and peut('boutique.vendre'):
        return url_for('boutique.vendre')
    return url_for('boutique.dashboard')


@boutique_bp.before_request
def deconnexion_inactivite():
    """Déconnexion automatique quand personne n'a touché l'application depuis X minutes
    (téléphone oublié, ordinateur partagé…)."""
    if not current_user.is_authenticated or not request.endpoint:
        return None
    boutique = boutique_connectee()
    minutes = boutique.deconnexion_minutes if boutique and boutique.deconnexion_minutes is not None else 15
    maintenant = time.time()
    derniere = session.get('vu_a')
    if minutes and (derniere is None or maintenant - derniere > minutes * 60):
        logout_user()
        session.pop('vu_a', None)
        if request.accept_mimetypes.best == 'application/json' or request.is_json or request.endpoint.split('.')[-1] in ARRIERE_PLAN:
            return jsonify(success=False, deconnecte=True, message='Session fermée'), 401
        flash(f"Vous avez été déconnecté après {minutes} minutes sans activité, pour protéger vos données. Reconnectez-vous.", 'warning')
        if request.method == 'GET' and request.endpoint != 'boutique.logout':
            session['apres_connexion'] = request.full_path.rstrip('?')
        return redirect(url_for('boutique.connexion'))
    if request.endpoint.split('.')[-1] not in ARRIERE_PLAN:
        session['vu_a'] = maintenant
    return None


@boutique_bp.before_request
def annonce_differee():
    """Nouveautés ajoutées après l'annonce du jour : elles partent le lendemain,
    dès que quelqu'un de la boutique ouvre LivraPlus."""
    if (request.method != 'GET' or not current_user.is_authenticated or not request.endpoint
            or request.endpoint.split('.')[-1] in ARRIERE_PLAN):
        return None
    boutique = boutique_connectee()
    if boutique and nouveautes.annonce_possible(boutique) and nouveautes.abonnes(boutique.id) and \
            Article.query.filter_by(boutique_id=boutique.id, annonce=nouveautes.EN_ATTENTE, archive=False).first():
        try:
            n, envoyes = nouveautes.annoncer(boutique)
            if n:
                flash(f'📣 Vos {n} nouveauté(s) d\'hier ont été annoncées : {envoyes} client(s) prévenu(s).', 'success')
        except Exception:                      # une annonce ratée ne bloque jamais la boutique
            db.session.rollback()
    return None


@boutique_bp.after_request
def retour_en_stock(reponse):
    """Après chaque action de la boutique (entrée de stock, inventaire, article modifié, commande annulée…) :
    les clients qui attendaient un article revenu sont prévenus."""
    if (request.method == 'POST' and reponse.status_code < 400 and request.endpoint
            and current_user.is_authenticated and request.endpoint.split('.')[-1] not in ARRIERE_PLAN):
        boutique = boutique_connectee()
        if boutique:
            try:
                bilan = demandes.verifier(boutique.id)
                if bilan:
                    flash(demandes.resume(bilan), 'success')
            except Exception:                  # une notification ratée ne bloque jamais la boutique
                db.session.rollback()
    return reponse


@boutique_bp.route('/activite')
@login_required
def activite():
    """Appelé par la page quand on la touche : garde la session ouverte."""
    return ('', 204)


@boutique_bp.before_request
def verifier_abonnement_et_activite():
    boutique = boutique_connectee()
    if not boutique or not request.endpoint:
        return None
    # Dernière activité (pour l'administrateur), au plus une écriture toutes les 10 minutes
    maintenant = datetime.utcnow()
    qui = current_user.vendeur if getattr(current_user, 'est_vendeur', False) else boutique
    if not qui.derniere_activite or (maintenant - qui.derniere_activite).total_seconds() > 600:
        qui.derniere_activite = maintenant
        if qui is not boutique:
            boutique.derniere_activite = maintenant
        db.session.commit()
    nom_page = request.endpoint.split('.')[-1]
    import moderation
    if nom_page not in OUVERT_SI_SANCTION and moderation.compte_bloque(boutique):
        s = moderation.compte_bloque(boutique)
        texte = ("Votre compte est " + ('banni' if s.type == 'banni' else 'suspendu')
                 + (f" jusqu'au {s.fin.strftime('%d/%m/%Y')}" if s.fin else '') + ". Vous pouvez contester la décision.")
        if request.accept_mimetypes.best == 'application/json' or request.is_json:
            return jsonify(success=False, message=texte), 403
        flash(texte, 'danger')
        return redirect(url_for('boutique.mes_sanctions'))
    if not modules_boutique.autorise(boutique, nom_page):
        texte = ("Ce module n'est pas activé pour votre boutique. Pour l'ajouter, contactez la gestion des abonnements LivraPlus.")
        if request.accept_mimetypes.best == 'application/json' or request.is_json:
            return jsonify(success=False, message=texte), 403
        flash(texte, 'warning')
        return redirect(url_for(modules_boutique.page_accueil(boutique)))
    if (nom_page == 'dashboard' and 'commandes' not in modules_boutique.actifs(boutique)
            and modules_boutique.page_accueil(boutique) != 'boutique.dashboard' and not abonnement.etat(boutique)['bloque']):
        return redirect(url_for(modules_boutique.page_accueil(boutique)))     # ex. boutique Mixx & Flooz seulement
    if nom_page in MODULE_BOUTIQUE and not abonnement.module_boutique(boutique):
        message = (f"La vente au comptoir (caisse, tickets, scanner, créances, approvisionnement…) est incluse dans "
                   f"les formules {abonnement.formules_avec_module()}.")
        if request.accept_mimetypes.best == 'application/json' or request.is_json:
            return jsonify(success=False, message=message), 402
        flash(message, 'warning')
        return redirect(url_for('boutique.abonnement_page'))
    if nom_page in OUVERT_SI_BLOQUE or not abonnement.etat(boutique)['bloque']:
        return None
    if abonnement.etat(boutique).get('essai_fini'):
        texte = ("Votre essai gratuit LivraPlus (formule Démarrage) est terminé : choisissez la formule Pro ou Premium "
                 "pour continuer. Le catalogue des clients continue de fonctionner.")
        if request.accept_mimetypes.best == 'application/json' or request.is_json:
            return jsonify(success=False, message=texte), 402
        flash(texte, 'danger')
        return redirect(url_for('boutique.dashboard'))
    if request.accept_mimetypes.best == 'application/json' or request.is_json:
        return jsonify(success=False, message="Abonnement LivraPlus non payé : espace suspendu"), 402
    flash("Abonnement LivraPlus non payé : l'espace boutique est suspendu (seul le tableau de bord reste ouvert). "
          "Le catalogue des clients et l'espace des livreurs continuent de fonctionner.", 'danger')
    return redirect(url_for('boutique.dashboard'))


@boutique_bp.before_request
def verifier_droits():
    if current_user.is_authenticated and request.endpoint and not peut(request.endpoint):
        if request.accept_mimetypes.best == 'application/json' or request.is_json:
            return jsonify(success=False, message='Accès réservé'), 403
        flash(f"Cette page est réservée{' au gérant' if request.endpoint.split('.')[-1] in GERANT_SEUL else ''}. "
              "Demandez l'accès au gérant de la boutique.", 'warning')
        return redirect(url_for('boutique.dashboard'))


def _alerte_moderation(boutique):
    """Sanction en cours (lives suspendus) ou avertissement des 7 derniers jours, pour le bandeau."""
    if boutique is None:
        return None
    import moderation
    from models import Sanction
    s = moderation.lives_bloques(boutique)
    if s:
        return s
    return (Sanction.query.filter(Sanction.boutique_id == boutique.id, Sanction.type == 'avertissement', Sanction.levee.is_(False),
                                  Sanction.debut >= datetime.utcnow() - timedelta(days=7)).first())


@boutique_bp.app_context_processor
def injecter_droits():
    boutique = boutique_connectee() if request.blueprint == 'boutique' else None
    return {'peut': peut, 'module_boutique': abonnement.module_boutique(boutique), 'etat_abonnement': abonnement.etat(boutique) if boutique else None,
            'formule_boutique': abonnement.infos_formule(boutique), 'certifie': abonnement.certifie,
            'alerte_moderation': _alerte_moderation(boutique),
            'deconnexion_minutes': (boutique.deconnexion_minutes if boutique and boutique.deconnexion_minutes is not None else 15),
            'durees_deconnexion': DUREES_DECONNEXION,
            'cle_push_boutique': notifications.cles_vapid()[0] if boutique else None}

# Boutiques et équipe (gérant, gestionnaire, caissier, vendeur) : simple à retenir et à taper sur un téléphone.
# Les essais répétés à la connexion sont bloqués (securite.py). Le compte administrateur garde une règle forte.
MDP_FORT = re.compile(r'^\S.{2,}\S$')   # 4 caractères au moins (code chiffré, lettres ou mélange)
MSG_MDP_FAIBLE = 'Le mot de passe doit contenir au moins 4 caractères : chiffres, lettres ou les deux (ex. : 2580 ou awa1)'


def lire_prix(valeur):
    try:
        prix = float((valeur or '').replace(' ', '').replace(',', '.'))
        return prix if prix >= 0 else None
    except ValueError:
        return None


MAX_VARIANTES = 400


def _propre(texte):
    """Nom ou valeur de choix : sans « | » ni « = » (réservés aux clés des variantes)."""
    return ' '.join((texte or '').replace('|', '/').replace('=', '-').split())[:30]


def valeurs_option(texte):
    """« 24-30, 32 » → 24, 25, …, 30, 32 ; « Noir, Vert » → Noir, Vert."""
    valeurs = []
    for morceau in (texte or '').split(','):
        plage = re.fullmatch(r'\s*(\d{1,4})\s*(?:-|à|a)\s*(\d{1,4})\s*', morceau)
        if plage and int(plage[1]) < int(plage[2]) <= int(plage[1]) + 60:
            valeurs += [str(n) for n in range(int(plage[1]), int(plage[2]) + 1)]
        elif _propre(morceau):
            valeurs.append(_propre(morceau))
    return list(dict.fromkeys(valeurs))[:60]


def lire_options_article(form):
    """Jusqu'à 3 choix : « option_nom_1 = Pointure », « option_valeurs_1 = 24-30 »."""
    options = {}
    for i in (1, 2, 3):
        nom = _propre(form.get(f'option_nom_{i}'))
        valeurs = valeurs_option(form.get(f'option_valeurs_{i}'))
        if nom and valeurs and nom not in options:
            options[nom] = valeurs
    return options or None


def enregistrer_variantes(article, form, type_mouvement, note):
    """Prix et stock de chaque variante, saisis dans le tableau de l'article.
    Renvoie un message d'erreur, ou None."""
    combinaisons = article.combinaisons()
    if len(combinaisons) > MAX_VARIANTES:
        article.stock_par_variante = False
        return (f'Trop de combinaisons ({len(combinaisons)}) : {MAX_VARIANTES} au maximum. '
                'Réduisez le nombre de valeurs.')
    existantes = {c for c, _ in combinaisons}
    prix_differents = bool(form.get('prix_variantes'))
    tableau = {c: dict(v) for c, v in (article.variantes or {}).items()}
    for cle in existantes:
        e = tableau.setdefault(cle, {})
        prix = lire_prix(form.get('vp::' + cle)) if prix_differents and (form.get('vp::' + cle) or '').strip() else None
        e['prix'] = prix if prix is not None and prix != article.prix else None
    erreur_code = None
    if 'codes_variantes_present' in form:
        vus = set()
        for cle in existantes:
            code = comptoir.propre(form.get('vc::' + cle))
            if code and (code in vus or code == article.code_barre or comptoir.deja_pris(article.boutique_id, code, article.id, cle)):
                erreur_code = f'Code-barres {code} déjà utilisé : non enregistré pour {article.libelle_cle(cle)}.'
                code = (tableau.get(cle) or {}).get('cb') if (tableau.get(cle) or {}).get('cb') != code else None
            if code:
                vus.add(code)
            tableau[cle]['cb'] = code
    article.variantes = tableau
    if article.options and form.get('suivre_variantes'):
        stocks = {}
        for cle in existantes:
            valeur = (form.get('vs::' + cle) or '').strip()
            stocks[cle] = int(valeur) if valeur.isdigit() else 0
        stock.regler_variantes(article, stocks, type_mouvement, note)
    elif article.stock_par_variante:
        article.stock_par_variante = False   # retour à un stock global (le total est gardé)
    # On oublie les variantes qui n'existent plus
    article.variantes = {c: v for c, v in (article.variantes or {}).items() if c in existantes} or None
    return erreur_code


def _categories(boutique_id):
    return sorted({c for (c,) in db.session.query(Article.categorie).filter(
        Article.boutique_id == boutique_id, Article.categorie.isnot(None)).distinct()})


def _lire_caisse_article(article, form):
    """Code-barres (unique dans la boutique), prix d'achat et affichage en ligne saisis sur la fiche article."""
    if 'en_ligne_present' in form:
        article.en_ligne = bool(form.get('en_ligne'))
    if 'categorie' in form:
        article.categorie = (form.get('categorie') or '').strip()[:60] or None
    if 'prix_achat' in form:
        article.prix_achat = lire_prix(form.get('prix_achat')) if (form.get('prix_achat') or '').strip() else None
    if 'code_barre' in form:
        code = comptoir.propre(form.get('code_barre'))
        if (form.get('code_barre') or '').strip() and not code:
            flash('Code-barres invalide : non enregistré.', 'warning')
        elif code and comptoir.deja_pris(article.boutique_id, code, article.id):
            flash(f'Le code-barres {code} est déjà celui de « {comptoir.deja_pris(article.boutique_id, code, article.id)} » : non enregistré.', 'warning')
        else:
            article.code_barre = code


def enregistrer_photos_choix(article, form):
    """Photo associée à chaque valeur d'un choix (ex. la photo de la chaussure noire)."""
    if not form.get('photos_choix_present'):
        return
    photos = [p for p in (article.photos_urls or []) if p]
    resultat = {}
    for option, valeurs in (article.options or {}).items():
        for valeur in valeurs:
            index = form.get(f'pc::{option}::{valeur}', type=int)
            if index is not None and 0 <= index < len(photos):
                resultat.setdefault(option, {})[valeur] = photos[index]
    article.photos_choix = resultat or None


def article_de_la_boutique(article_id):
    article = Article.query.get_or_404(article_id)
    return article if article.boutique_id == current_user.id else None


def liens_whatsapp_livraison(commande):
    """(lien pour prévenir le client, lien pour envoyer la course au livreur)."""
    # Le livreur valide depuis son espace (toutes ses courses), sinon via le lien de la commande
    lien_livraison = (url_for('client.espace_livreur', code=commande.livreur.code_acces, _external=True)
                      if commande.livreur.code_acces else
                      url_for('client.livraison', code=commande.code_livraison, _external=True))
    return (msg.lien_whatsapp(commande.client_telephone, msg.livreur_en_route_client(commande)),
            msg.lien_whatsapp(commande.livreur.telephone, msg.course_livreur(commande, lien_livraison)))


def confier_au_livreur(commande, livreur):
    """Confirmer = confier à un livreur : la commande part aussitôt en livraison."""
    stock.confier(commande, livreur)


def zones_actives():
    return Zone.query.filter_by(boutique_id=current_user.id, active=True).order_by(Zone.nom).all()


def commande_de_la_boutique(commande_id):
    commande = Commande.query.get_or_404(commande_id)
    return commande if commande.boutique_id == current_user.id else None

# ==================== INSCRIPTION & CONNEXION ====================

@boutique_bp.route('/inscription', methods=['GET', 'POST'])
def inscription():
    if request.method == 'POST':
        email = (request.form.get('email') or '').strip().lower()
        mot_de_passe = request.form.get('mot_de_passe') or ''

        if mot_de_passe != request.form.get('confirmer_mdp'):
            flash('Les mots de passe ne correspondent pas', 'danger')
            return redirect(url_for('boutique.inscription'))

        if not MDP_FORT.match(mot_de_passe):
            flash(MSG_MDP_FAIBLE, 'danger')
            return redirect(url_for('boutique.inscription'))

        if Boutique.query.filter(db.func.lower(Boutique.email) == email).first():
            flash('Cet email est déjà utilisé', 'danger')
            return redirect(url_for('boutique.inscription'))

        nouvelle_boutique = Boutique(
            nom_boutique=request.form.get('nom_boutique'),
            proprietaire_nom=request.form.get('proprietaire_nom'),
            proprietaire_prenom=request.form.get('proprietaire_prenom'),
            email=email,
            question_secrete=request.form.get('question_secrete'),
            whatsapp=request.form.get('whatsapp'),
            active=False  # En attente d'activation par l'admin
        )
        nouvelle_boutique.set_mot_de_passe(mot_de_passe)
        nouvelle_boutique.set_reponse_secrete(request.form.get('reponse_secrete') or '')

        db.session.add(nouvelle_boutique)
        db.session.commit()

        flash('Inscription réussie ! En attente d\'activation par l\'administrateur.', 'success')
        return redirect(url_for('boutique.connexion'))

    return render_template('boutique/inscription.html')

@boutique_bp.route('/connexion', methods=['GET', 'POST'])
def connexion():
    if current_user.is_authenticated and hasattr(current_user, 'nom_boutique'):
        return redirect(url_for('boutique.dashboard'))
    if request.method == 'POST':
        email = (request.form.get('email') or '').strip().lower()
        attente = securite.bloque(request, email)
        if attente:
            flash(f'Trop d\'essais incorrects. Réessayez dans {attente} minute(s), ou utilisez « Mot de passe oublié ».', 'danger')
            return render_template('boutique/connexion.html'), 429
        boutique = Boutique.query.filter(db.func.lower(Boutique.email) == email).first()

        if boutique and boutique.verifier_mot_de_passe(request.form.get('mot_de_passe') or ''):
            if not boutique.active:
                flash('Votre compte n\'est pas encore activé par l\'administrateur', 'warning')
                return redirect(url_for('boutique.connexion'))

            securite.succes(request, email)
            login_user(boutique, remember=True)
            ouvrir_session()
            flash(f'Bonjour {boutique.proprietaire_prenom} !', 'success')
            return redirect(page_apres_connexion())

        # Membre de l'équipe (vendeur, caissier, gestionnaire)
        vendeur = Vendeur.query.filter(db.func.lower(Vendeur.email) == email).first()
        if not boutique and vendeur and vendeur.verifier_mot_de_passe(request.form.get('mot_de_passe') or ''):
            if not vendeur.actif or not vendeur.boutique.active:
                flash("Votre compte est désactivé. Contactez le gérant de la boutique.", 'warning')
                return redirect(url_for('boutique.connexion'))
            securite.succes(request, email)
            db.session.commit()            # (mot de passe repris de Ma Boutik : converti au format sûr)
            login_user(EspaceVendeur(vendeur), remember=True)
            ouvrir_session()
            flash(f'Bonjour {vendeur.prenom} ! ({vendeur.role_libelle} · {vendeur.boutique.nom_boutique})', 'success')
            return redirect(page_apres_connexion())
        securite.echec(request, email)
        flash('Email ou mot de passe incorrect', 'danger')

    return render_template('boutique/connexion.html')

# ==================== FACE ID / EMPREINTE (WebAuthn) ====================

@boutique_bp.route('/connexion/biometrie/options', methods=['POST'])
def biometrie_connexion_options():
    options_json, challenge = webauthn_service.options_connexion(request, (request.get_json(silent=True) or {}).get('email'))
    session['webauthn_connexion'] = challenge
    return jsonify(success=True, options=json.loads(options_json))

@boutique_bp.route('/connexion/biometrie/verifier', methods=['POST'])
def biometrie_connexion_verifier():
    challenge = session.pop('webauthn_connexion', None)
    if not challenge:
        return jsonify(success=False, error='Session expirée, réessayez.'), 400
    try:
        boutique = webauthn_service.verifier_connexion(request, (request.get_json(silent=True) or {}).get('credential'), challenge)
    except Exception as e:
        return jsonify(success=False, error=str(e) if isinstance(e, ValueError) else 'Vérification refusée.'), 400
    if not boutique.active:
        return jsonify(success=False, error="Votre compte n'est pas encore activé par l'administrateur."), 403
    login_user(boutique, remember=True)
    ouvrir_session()
    return jsonify(success=True, redirect=page_apres_connexion())

@boutique_bp.route('/biometrie/inscription/options', methods=['POST'])
@login_required
def biometrie_inscription_options():
    options_json, challenge = webauthn_service.options_inscription(request, current_user)
    session['webauthn_inscription'] = challenge
    return jsonify(success=True, options=json.loads(options_json))

@boutique_bp.route('/biometrie/inscription/verifier', methods=['POST'])
@login_required
def biometrie_inscription_verifier():
    challenge = session.pop('webauthn_inscription', None)
    if not challenge:
        return jsonify(success=False, error='Session expirée, réessayez.'), 400
    data = request.get_json(silent=True) or {}
    try:
        webauthn_service.verifier_inscription(request, current_user, data.get('credential'), challenge, data.get('libelle'))
    except Exception as e:
        return jsonify(success=False, error=f"Échec de l'enregistrement : {e}"), 400
    return jsonify(success=True)

@boutique_bp.route('/biometrie/retirer/<int:cle_id>', methods=['POST'])
@login_required
def biometrie_retirer(cle_id):
    cle = CleBiometrique.query.filter_by(id=cle_id, boutique_id=current_user.id).first_or_404()
    db.session.delete(cle)
    db.session.commit()
    flash('Appareil retiré : il ne peut plus se connecter par Face ID / empreinte', 'warning')
    return redirect(url_for('boutique.dashboard'))

# ==================== LIEN CLIENTS ====================

@boutique_bp.route('/regenerer_lien', methods=['POST'])
@login_required
def regenerer_lien():
    current_user.lien_public = nouveau_code_lien()
    db.session.commit()
    flash('Nouveau lien créé : l\'ancien lien ne fonctionne plus. Partagez le nouveau à vos clients.', 'success')
    return redirect(url_for('boutique.dashboard'))

@boutique_bp.route('/mot_passe_oublie', methods=['GET', 'POST'])
def mot_passe_oublie():
    if request.method == 'POST':
        email = (request.form.get('email') or '').strip().lower()
        nouveau_mdp = request.form.get('nouveau_mdp') or ''
        attente = securite.bloque(request, 'oubli:' + email)
        if attente:
            flash(f'Trop d\'essais incorrects. Réessayez dans {attente} minute(s).', 'danger')
            return render_template('boutique/mot_passe_oublie.html'), 429
        boutique = Boutique.query.filter(db.func.lower(Boutique.email) == email).first()
        bonne_reponse = boutique and boutique.verifier_reponse_secrete(request.form.get('reponse_secrete') or '')
        if not bonne_reponse:
            securite.echec(request, 'oubli:' + email)

        if bonne_reponse:
            if MDP_FORT.match(nouveau_mdp):
                boutique.set_mot_de_passe(nouveau_mdp)
                db.session.commit()
                flash('Mot de passe réinitialisé avec succès !', 'success')
                return redirect(url_for('boutique.connexion'))
            flash(MSG_MDP_FAIBLE, 'danger')
        else:
            flash('Email ou réponse incorrecte', 'danger')

    return render_template('boutique/mot_passe_oublie.html')

@boutique_bp.route('/logout')
def logout():
    logout_user()
    session.pop('vu_a', None)
    if request.args.get('inactif'):
        minutes = request.args.get('inactif', type=int) or 15
        flash(f"Vous avez été déconnecté après {minutes} minutes sans activité, pour protéger vos données. Reconnectez-vous.", 'warning')
    else:
        flash('Déconnexion réussie', 'success')
    return redirect(url_for('boutique.connexion'))

# ==================== TABLEAU DE BORD BOUTIQUE ====================

@boutique_bp.route('/dashboard')
@login_required
def dashboard():
    """Accueil : ce qu'il faut faire maintenant, les chiffres du jour, les dernières commandes."""
    b = current_user
    base = Commande.query.filter_by(boutique_id=b.id)
    compte = lambda *f: base.filter(*f).count()
    nouvelles = compte(Commande.statut == 'nouvelle')
    confirmees = base.filter(Commande.statut == 'confirmee').all()
    a_confier = [c for c in confirmees if not c.est_retrait and not c.proposee_at]
    en_attente_livreur = [c for c in confirmees if not c.est_retrait and c.proposee_at]
    a_retirer = [c for c in confirmees if c.est_retrait]
    echecs = compte(Commande.statut == 'echec')
    en_route = compte(Commande.statut == 'en_livraison')
    non_lus = discussions.non_lus_boutique(b.id)
    ruptures = Article.query.filter(Article.boutique_id == b.id, Article.archive.is_(False),
                                    Article.stock.isnot(None), Article.stock <= 0).count()
    pluriel = lambda n, mot: f"{n} {mot}{'s' if n > 1 else ''}"
    a_faire = [x for x in [
        (url_for('boutique.commandes', vue='a_valider'), 'fa-inbox', 'red', nouvelles,
         f"{pluriel(nouvelles, 'commande')} à valider", "Vérifiez et validez : le client est prévenu"),
        (url_for('boutique.commandes', vue='a_livrer'), 'fa-bullhorn', 'orange', len(a_confier),
         f"{pluriel(len(a_confier), 'commande')} à confier à un livreur", "Proposez-les aux livreurs disponibles"),
        (url_for('boutique.commandes', statut='echec'), 'fa-triangle-exclamation', 'red', echecs,
         f"{pluriel(echecs, 'livraison')} en échec", "Recontactez le client puis relancez"),
        (url_for('boutique.commandes', vue='a_livrer'), 'fa-hourglass-half', 'amber', len(en_attente_livreur),
         "En attente qu'un livreur accepte", "Proposées aux livreurs : vous serez prévenu"),
        (url_for('boutique.commandes', vue='a_livrer'), 'fa-store', 'green', len(a_retirer),
         f"{pluriel(len(a_retirer), 'client')} attendu{'s' if len(a_retirer) > 1 else ''} à la boutique", "Commandes à remettre sur place"),
        (url_for('boutique.livraisons'), 'fa-motorcycle', 'purple', en_route,
         f"{pluriel(en_route, 'livraison')} en route", "Suivez les livreurs sur la carte"),
        (url_for('boutique.discussions_liste'), 'fa-comments', 'green', non_lus,
         f"{pluriel(non_lus, 'message')} non lu{'s' if non_lus > 1 else ''}", "Clients et livreurs vous ont écrit"),
        (url_for('boutique.inventaire'), 'fa-box-open', 'gray', ruptures if peut('boutique.inventaire') else 0,
         f"{pluriel(ruptures, 'article')} en rupture de stock", "Réapprovisionnez ou archivez"),
    ] if x[3]]

    # Pour bien démarrer : ce qui manque encore à la boutique
    etapes = [
        (bool(Article.query.filter_by(boutique_id=b.id, archive=False).first()), url_for('boutique.ajouter_article'), 'Ajoutez vos premiers articles (avec photos)'),
        (bool(b.zones) or not peut('boutique.zones_modele'), url_for('boutique.zones_modele') if peut('boutique.zones_modele') else '#',
         'Paramétrez vos zones et prix de livraison'),
        (bool(Livreur.query.filter_by(boutique_id=b.id, actif=True).first()), url_for('boutique.livreurs'), 'Ajoutez vos livreurs'),
        (bool(b.adresse), url_for('boutique.profil'), "Indiquez l'adresse de la boutique (point de départ)"),
        (bool(b.logo_url), url_for('boutique.profil'), 'Ajoutez votre logo'),
    ]
    a_configurer = [(lien, texte) for fait, lien, texte in etapes if not fait]

    debut_jour = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    livrees_jour = base.filter(Commande.statut == 'livree', Commande.date_livraison >= debut_jour).all()
    solde_caisse = db.session.query(db.func.coalesce(db.func.sum(MouvementCaisse.montant), 0)).filter(
        MouvementCaisse.boutique_id == b.id).scalar()
    return render_template('boutique/dashboard.html', a_faire=a_faire, a_configurer=a_configurer,
                           etapes_faites=len(etapes) - len(a_configurer), etapes_total=len(etapes),
                           du_jour=compte(Commande.date_commande >= debut_jour),
                           livrees_jour=len(livrees_jour), encaisse_jour=sum(c.net_articles for c in livrees_jour),
                           solde_caisse=solde_caisse, chez_livreurs=sum(caisse.a_remettre(c) for c in _livrees_non_reglees()),
                           dernieres=base.order_by(Commande.date_commande.desc()).limit(5).all(), fcfa=msg.fcfa)


@boutique_bp.route('/partager')
@login_required
def partager():
    """Partager le catalogue : lien + message prêt pour le statut WhatsApp."""
    b = boutique_connectee()
    lien = url_for('client.catalogue', code=b.lien_public, _external=True)
    return render_template('boutique/partager.html', lien_catalogue=lien,
                           message_statut=msg.message_statut(b, lien),
                           message_statut_brut=b.message_statut or msg.message_statut_defaut(b),
                           message_statut_perso=bool(b.message_statut))

# ==================== GESTION DU LOGO ====================

@boutique_bp.route('/logo')
@login_required
def gerer_logo():
    return redirect(url_for('boutique.profil'))

@boutique_bp.route('/profil', methods=['GET', 'POST'])
@login_required
def profil():
    """Identité de la boutique : nom, logo, description, adresse, WhatsApp."""
    if request.method == 'POST':
        nom = (request.form.get('nom_boutique') or '').strip()
        if not nom:
            flash('Le nom de la boutique est obligatoire', 'danger')
            return redirect(url_for('boutique.profil'))
        current_user.nom_boutique = nom[:100]
        current_user.description = (request.form.get('description') or '').strip() or None
        current_user.adresse = (request.form.get('adresse') or '').strip()[:255] or None
        try:
            lat, lng = float(request.form.get('latitude') or ''), float(request.form.get('longitude') or '')
            current_user.latitude, current_user.longitude = (lat, lng) if -90 <= lat <= 90 and -180 <= lng <= 180 else (None, None)
        except ValueError:
            current_user.latitude = current_user.longitude = None
        whatsapp = (request.form.get('whatsapp') or '').strip()
        if whatsapp:
            current_user.whatsapp = whatsapp
        if request.form.get('mode_frais') in ('livreur_garde', 'boutique_collecte'):
            current_user.mode_frais = request.form['mode_frais']
        duree = request.form.get('deconnexion_minutes', type=int)
        if duree in dict(DUREES_DECONNEXION):
            current_user.deconnexion_minutes = duree

        logo = request.files.get('logo')
        if logo and logo.filename:
            url = enregistrer_photo(logo, current_user.id, taille_max=TAILLE_LOGO_PX)
            if url:
                ancien = current_user.logo_url
                current_user.logo_url = url
                supprimer_photo_stockee(ancien, current_user.id)
            else:
                flash('Le logo n\'est pas une image valide : il n\'a pas été changé', 'warning')
        if request.form.get('retirer_logo') and not (logo and logo.filename):
            supprimer_photo_stockee(current_user.logo_url, current_user.id)
            current_user.logo_url = None
        db.session.commit()
        flash('Votre boutique est à jour !', 'success')
        return redirect(url_for('boutique.profil'))

    return render_template('boutique/profil.html')

# ==================== GESTION DES ARTICLES ====================

@boutique_bp.route('/articles')
@login_required
def articles():
    articles_list = Article.query.filter_by(boutique_id=current_user.id, archive=False).order_by(Article.created_at.desc()).all()
    b = boutique_connectee()
    recentes = [a for a in articles_list if a.annonce == nouveautes.EN_ATTENTE] or articles_list[:5]
    return render_template('boutique/articles.html', articles=articles_list, archives=False,
                           nb_abonnes=nouveautes.abonnes(b.id), en_attente=nouveautes.en_attente(b.id),
                           annonce_possible=nouveautes.annonce_possible(b), derniere_annonce=b.derniere_annonce,
                           demandes_par_article=_demandes_par_article(b.id),
                           lien_wa_nouveautes='https://wa.me/?text=' + quote(nouveautes.message_whatsapp(b, recentes)) if recentes else None)

def _demandes_par_article(boutique_id):
    compte = {}
    for d in demandes.en_attente(boutique_id).all():
        compte[d.article_id] = compte.get(d.article_id, 0) + 1
    return compte


# ==================== DEMANDES D'ARTICLES ÉPUISÉS ====================

@boutique_bp.route('/demandes')
@login_required
def demandes_clients():
    """Clients qui attendent un article épuisé (avec leur message)."""
    from models import DemandeArticle
    b = boutique_connectee()
    vue = request.args.get('vue', 'attente')
    vue = vue if vue in ('attente', 'prevenus') else 'attente'
    demandes.verifier(b.id)                    # un article revenu sans action (ex. commande annulée par le client)
    q = DemandeArticle.query.filter_by(boutique_id=b.id)
    if vue == 'attente':
        liste = q.filter_by(statut=DemandeArticle.ATTENTE).all()
        liste.sort(key=lambda d: (d.revenu_at is None, d.created_at))       # « revenu, à prévenir » d'abord
    else:
        liste = (q.filter(DemandeArticle.statut != DemandeArticle.ATTENTE)
                 .order_by(DemandeArticle.created_at.desc()).limit(200).all())
        liste.sort(key=lambda d: d.prevenu_at or d.created_at, reverse=True)
    reserves = stock.reserves(b.id)
    dispo = {d.id: demandes.disponible(d, reserves) for d in liste}
    nouvelles = {d.id for d in liste if not d.vue}
    page = render_template('boutique/demandes.html', liste=liste, vue=vue, dispo=dispo, nouvelles=nouvelles,
                           nb_attente=demandes.en_attente(b.id).count(), lien_wa=demandes.lien_whatsapp)
    if nouvelles:
        for d in liste:
            d.vue = True
        db.session.commit()
    return page


def _demande_de_la_boutique(demande_id):
    from models import DemandeArticle
    d = db.session.get(DemandeArticle, demande_id)
    b = boutique_connectee()
    if not d or not b or d.boutique_id != b.id:
        abort(404)
    return d


@boutique_bp.route('/demandes/<int:demande_id>/prevenir', methods=['POST'])
@login_required
def prevenir_demande(demande_id):
    """La boutique fait signe au client : notification sur son téléphone et/ou WhatsApp."""
    d = _demande_de_la_boutique(demande_id)
    par = qui() or boutique_connectee().nom_boutique
    lien = demandes.lien_whatsapp(d)
    envoye = demandes.prevenir(d, par)
    if request.form.get('mode') == 'whatsapp':
        return redirect(lien)
    if envoye:
        flash(f'🔔 {d.nom} a reçu une notification sur son téléphone : « {d.designation} » est disponible.', 'success')
    else:
        flash(f"{d.nom} n'a pas activé les notifications (ou les a coupées) : prévenez-le par WhatsApp.", 'warning')
    return redirect(url_for('boutique.demandes_clients', vue=request.form.get('vue') or 'attente'))


@boutique_bp.route('/demandes/<int:demande_id>/classer', methods=['POST'])
@login_required
def classer_demande(demande_id):
    """Ne plus attendre (article abandonné, client servi autrement…) — ou remettre en attente."""
    from models import DemandeArticle
    d = _demande_de_la_boutique(demande_id)
    if request.form.get('remettre'):
        d.statut, d.prevenu_at, d.prevenu_par, d.revenu_at = DemandeArticle.ATTENTE, None, None, None
        flash(f'La demande de {d.nom} est de nouveau en attente.', 'success')
    else:
        d.statut, d.vue = DemandeArticle.CLASSEE, True
        d.prevenu_at, d.prevenu_par = datetime.utcnow(), f'classée par {qui() or "la boutique"}'
        flash(f'Demande de {d.nom} classée (le client ne sera pas prévenu).', 'info')
    db.session.commit()
    return redirect(url_for('boutique.demandes_clients', vue=request.form.get('vue') or 'attente'))


# ==================== VENTE AU COMPTOIR ====================

@boutique_bp.route('/vendre')
@login_required
def vendre():
    """Caisse : on scanne (douchette ou caméra) ou on cherche, on encaisse, le stock baisse."""
    b = boutique_connectee()
    return render_template('boutique/vendre.html', catalogue=comptoir.catalogue_caisse(b.id), modes=comptoir.MODES_PAIEMENT,
                           vendeur=qui() or b.nom_boutique)


@boutique_bp.route('/vendre', methods=['POST'])
@login_required
def vendre_valider():
    d = request.get_json(silent=True) or {}
    b = boutique_connectee()
    commande, erreur = comptoir.vendre(b, d.get('lignes') or [], d.get('remise'), d.get('mode'), d.get('recu'),
                                       d.get('client_nom'), d.get('client_tel'), qui() or b.nom_boutique, d.get('paye'))
    if erreur:
        return jsonify(success=False, message=erreur), 400
    monnaie = (commande.montant_recu - commande.total) if commande.montant_recu is not None else None
    return jsonify(success=True, id=commande.id, numero=commande.numero, total=commande.total,
                   monnaie=monnaie, reste_du=commande.reste_du, ticket=url_for('boutique.ticket_vente', commande_id=commande.id),
                   stocks=comptoir.stocks_apres_vente(commande))


@boutique_bp.route('/vente/<int:commande_id>/ticket')
@login_required
def ticket_vente(commande_id):
    commande = Commande.query.filter_by(id=commande_id, boutique_id=boutique_connectee().id).first_or_404()
    lignes = [f"🧾 *{commande.boutique.nom_boutique}*", f"Ticket n°{commande.numero} · {commande.date_commande.strftime('%d/%m/%Y %H:%M')}", '']
    for l in commande.articles_json:
        lignes.append(f"{l['quantite']} × {l['nom']} : {msg.fcfa(l['prix'] * l['quantite'])}"
                      + (f" (au lieu de {msg.fcfa(l['prix_normal'] * l['quantite'])})" if l.get('prix_normal', l['prix']) > l['prix'] else ''))
    if commande.remise:
        lignes.append(f"Remise : -{msg.fcfa(commande.remise)}")
    lignes.append(f"*Total : {msg.fcfa(commande.total)}*")
    if commande.reste_du:
        lignes += [f"Déjà payé : {msg.fcfa(commande.montant_paye or 0)}", f"*Reste à payer : {msg.fcfa(commande.reste_du)}*"]
    lignes += ['', 'Merci pour votre achat ! 🙏']
    texte = '\n'.join(lignes)
    lien_wa = (msg.lien_whatsapp(commande.client_telephone, texte) if commande.client_telephone
               else 'https://wa.me/?text=' + quote(texte))
    return render_template('boutique/ticket.html', commande=commande, modes=comptoir.MODES_PAIEMENT, lien_wa=lien_wa,
                           retour=request.args.get('retour') or url_for('boutique.vendre'))


@boutique_bp.route('/ventes')
@login_required
def ventes_jour():
    """Caisse du jour (comme « Caisse journalière » de Ma Boutik) : le vendeur voit ses ventes,
    le gérant / caissier voit tout le monde et peut annuler."""
    b = boutique_connectee()
    try:
        jour = datetime.strptime(request.args.get('jour') or '', '%Y-%m-%d').date()
    except ValueError:
        jour = datetime.utcnow().date()
    debut = datetime.combine(jour, datetime.min.time())
    tout_voir = peut('boutique.annuler_vente')
    moi = qui() or b.nom_boutique
    q = Commande.query.filter(Commande.boutique_id == b.id, Commande.source == 'comptoir',
                              Commande.date_commande >= debut, Commande.date_commande < debut + timedelta(days=1))
    vendeur = request.args.get('vendeur') if tout_voir else moi
    if vendeur:
        q = q.filter(Commande.saisie_par == vendeur)
    ventes = q.order_by(Commande.date_commande.desc()).all()
    valides = [v for v in ventes if v.statut in ('livree', 'retournee')]
    par_mode, credit_jour = {}, 0
    for v in valides:
        paye_vente = v.total if v.montant_paye is None else v.montant_paye - sum(
            p.montant for p in v.paiements_creance if p.statut == 'valide')
        credit_jour += v.total - paye_vente
        par_mode[v.mode_paiement or 'especes'] = par_mode.get(v.mode_paiement or 'especes', 0) + paye_vente
    pq = PaiementCreance.query.filter(PaiementCreance.boutique_id == b.id, PaiementCreance.statut != 'refuse',
                                      PaiementCreance.date >= debut, PaiementCreance.date < debut + timedelta(days=1))
    if vendeur:
        pq = pq.filter(PaiementCreance.par == vendeur)
    paiements_creance = pq.all()
    for p in paiements_creance:
        par_mode[p.mode] = par_mode.get(p.mode, 0) + p.montant
    benefices = [comptoir.benefice(v) for v in valides]
    # Pour le gérant : prix normal, prix vendu, remise accordée, gain ou perte de chaque vente
    # Gains, pertes et remises : gérant et gestionnaire seulement (ni vendeur ni caissier)
    voir_gains = not getattr(current_user, 'est_vendeur', False) or current_user.role == 'gestionnaire'
    details = {v.id: dict(comptoir.ecarts(v), benefice=comptoir.benefice(v)) for v in valides} if voir_gains else {}
    remises_jour = sum(d['remise'] for d in details.values() if d['remise'] > 0)
    ventes_remisees = sum(1 for d in details.values() if d['remise'] > 0)
    pertes = [d['benefice'] for d in details.values() if d['benefice'] is not None and d['benefice'] < 0]
    vendeurs = sorted({v for (v,) in db.session.query(Commande.saisie_par).filter(
        Commande.boutique_id == b.id, Commande.source == 'comptoir', Commande.saisie_par.isnot(None)).distinct()}) if tout_voir else []
    return render_template('boutique/ventes_jour.html', ventes=ventes, jour=jour, total=sum(par_mode.values()),
                           details=details, remises_jour=remises_jour, ventes_remisees=ventes_remisees,
                           pertes_nb=len(pertes), pertes_total=-sum(pertes),
                           credit_jour=credit_jour, paiements_creance=paiements_creance,
                           nb=len(valides), articles=sum(l['quantite'] for v in valides for l in v.articles_json),
                           par_mode=par_mode, modes=comptoir.MODES_PAIEMENT, tout_voir=tout_voir, vendeur=vendeur,
                           vendeurs=vendeurs, benefice=sum(x for x in benefices if x is not None) if voir_gains and any(x is not None for x in benefices) else None,
                           benefice_partiel=any(x is None for x in benefices), hier=jour - timedelta(days=1),
                           demain=jour + timedelta(days=1) if jour < datetime.utcnow().date() else None)


@boutique_bp.route('/ventes/<int:commande_id>/annuler', methods=['POST'])
@login_required
def annuler_vente(commande_id):
    """Annule une vente au comptoir : le stock revient, l'argent sort de la caisse."""
    commande = Commande.query.filter_by(id=commande_id, boutique_id=boutique_connectee().id, source='comptoir').first_or_404()
    refus = stock.refus_transition(commande, 'annulee')
    if refus:
        flash(refus, 'danger')
    elif commande.statut != 'annulee':
        stock.changer_statut(commande, 'annulee')
        motif = (request.form.get('motif') or '').strip()[:150]
        commande.instructions = ((commande.instructions or '') + f"\nAnnulée par {qui() or 'la boutique'}" + (f' : {motif}' if motif else '')).strip()
        db.session.commit()
        flash(f'Vente n°{commande.numero} annulée : le stock est remis et {msg.fcfa(commande.total)} sont sortis de la caisse.', 'success')
    return redirect(request.form.get('retour') or url_for('boutique.ventes_jour'))


# ==================== CRÉANCES (ventes à crédit) ====================

@boutique_bp.route('/creances')
@login_required
def page_creances():
    b = boutique_connectee()
    vue = request.args.get('vue') if request.args.get('vue') in ('cours', 'soldees', 'valider') else 'cours'
    valideur = peut('boutique.valider_paiement_creance')
    ouvertes = creances.ouvertes(b.id)
    # Regroupées par client (même numéro = même client)
    clients = {}
    for c in ouvertes:
        k = msg.numero_wa(c.client_telephone) or c.client_nom.lower()
        g = clients.setdefault(k, {'nom': c.client_nom, 'telephone': c.client_telephone, 'du': 0, 'ventes': []})
        g['du'] += c.reste_du
        g['ventes'].append(c)
    soldees = []
    if vue == 'soldees':
        soldees = (Commande.query.join(PaiementCreance).filter(Commande.boutique_id == b.id, Commande.reste_du <= 0.001)
                   .order_by(Commande.date_commande.desc()).distinct().limit(100).all())
    return render_template('boutique/creances.html', vue=vue, clients=sorted(clients.values(), key=lambda g: -g['du']),
                           total=sum(g['du'] for g in clients.values()), attente=creances.en_attente(b.id) if valideur else [],
                           valideur=valideur, soldees=soldees, modes=comptoir.MODES_PAIEMENT,
                           relance=lambda c: msg.lien_whatsapp(c.client_telephone, creances.message_relance(c)),
                           attente_sur=creances.attente_sur)


@boutique_bp.route('/creances/<int:commande_id>/payer', methods=['POST'])
@login_required
def payer_creance(commande_id):
    """Le client rembourse (tout ou partie). Par un vendeur : en attente de validation du gérant."""
    commande = Commande.query.filter_by(id=commande_id, boutique_id=boutique_connectee().id).first_or_404()
    valideur = peut('boutique.valider_paiement_creance')
    p, erreur = creances.payer(commande, request.form.get('montant'), request.form.get('mode'),
                               qui() or boutique_connectee().nom_boutique, valideur)
    if erreur:
        flash(erreur, 'danger')
    elif valideur:
        flash(f'{msg.fcfa(p.montant)} encaissés de {commande.client_nom}.'
              + (f' Il reste {msg.fcfa(commande.reste_du)}.' if commande.reste_du else ' Créance soldée ✓'), 'success')
    else:
        flash(f'{msg.fcfa(p.montant)} de {commande.client_nom} enregistrés : en attente de validation du gérant.', 'info')
        notifications.envoyer_boutique(boutique_connectee().id, f'💰 Paiement de créance à valider',
                                       f'{p.par} a reçu {msg.fcfa(p.montant)} de {commande.client_nom}.',
                                       url_for('boutique.page_creances', vue='valider', _external=True), tag=f'creance-{p.id}')
    return redirect(request.form.get('retour') or url_for('boutique.page_creances'))


def _paiement_de_la_boutique(paiement_id):
    p = db.session.get(PaiementCreance, paiement_id)
    if not p or p.boutique_id != boutique_connectee().id:
        abort(404)
    return p


@boutique_bp.route('/creances/paiement/<int:paiement_id>/valider', methods=['POST'])
@login_required
def valider_paiement_creance(paiement_id):
    p = _paiement_de_la_boutique(paiement_id)
    erreur = creances.valider(p, qui() or boutique_connectee().nom_boutique)
    flash(erreur or f'Paiement de {msg.fcfa(p.montant)} validé : entré en caisse.', 'danger' if erreur else 'success')
    return redirect(url_for('boutique.page_creances', vue='valider'))


@boutique_bp.route('/creances/paiement/<int:paiement_id>/refuser', methods=['POST'])
@login_required
def refuser_paiement_creance(paiement_id):
    p = _paiement_de_la_boutique(paiement_id)
    erreur = creances.refuser(p, qui() or boutique_connectee().nom_boutique, request.form.get('motif'))
    flash(erreur or f'Paiement de {msg.fcfa(p.montant)} refusé : la créance reste due.', 'danger' if erreur else 'warning')
    return redirect(url_for('boutique.page_creances', vue='valider'))


# ==================== ÉTIQUETTES CODE-BARRES ====================

def _lignes_etiquettes(boutique_id):
    """Une ligne par article (ou par variante) : de quoi imprimer son étiquette."""
    lignes = []
    for a in Article.query.filter_by(boutique_id=boutique_id, archive=False).order_by(Article.numero).all():
        if a.options:
            for cle, choisis in a.combinaisons():
                cb_v = ((a.variantes or {}).get(cle) or {}).get('cb')
                lignes.append({'id': f'{a.id}::{cle}', 'n': a.numero, 'nom': a.nom, 'choix': a.libelle_choix(choisis),
                               'prix': a.prix_de(cle), 'code': cb_v or a.code_barre, 'propre': bool(cb_v),
                               'stock': a.stock_variante(cle) if a.suit_variantes else None})
        else:
            lignes.append({'id': str(a.id), 'n': a.numero, 'nom': a.nom, 'choix': None, 'prix': a.prix,
                           'code': a.code_barre, 'propre': True, 'stock': a.stock})
    return lignes


@boutique_bp.route('/etiquettes')
@login_required
def etiquettes():
    """Choisir les articles, créer les codes manquants, imprimer les étiquettes à coller."""
    b = boutique_connectee()
    return render_template('boutique/etiquettes.html', lignes=_lignes_etiquettes(b.id), boutique=b)


@boutique_bp.route('/etiquettes/codes', methods=['POST'])
@login_required
def etiquettes_codes():
    """Crée un code-barres interne pour chaque article / variante choisi qui n'en a pas."""
    b = boutique_connectee()
    crees = 0
    for ident in request.form.getlist('ids'):
        article_id, _, cle = ident.partition('::')
        a = Article.query.filter_by(id=int(article_id) if article_id.isdigit() else 0, boutique_id=b.id).first()
        if not a:
            continue
        if cle and cle in dict(a.combinaisons()):
            tableau = {c: dict(v) for c, v in (a.variantes or {}).items()}
            if not (tableau.get(cle) or {}).get('cb'):
                tableau.setdefault(cle, {})['cb'] = comptoir.code_interne(b.id)
                a.variantes = tableau
                crees += 1
        elif not cle and not a.code_barre:
            a.code_barre = comptoir.code_interne(b.id)
            crees += 1
        db.session.flush()
    db.session.commit()
    flash(f'{crees} code{"s" if crees > 1 else ""}-barres créé{"s" if crees > 1 else ""}. Imprimez maintenant les étiquettes.' if crees
          else 'Les articles choisis ont déjà leur code-barres.', 'success' if crees else 'info')
    return redirect(url_for('boutique.etiquettes', choix=','.join(request.form.getlist('ids'))))


# ==================== DEMANDES AU GÉRANT ====================

@boutique_bp.route('/validations')
@login_required
def validations():
    """Gérant / caissier : tout ce qui attend son accord. Vendeur : ses demandes et le formulaire de charge."""
    from models import DemandeGerant
    b = boutique_connectee()
    valideur = peut('boutique.traiter_demande_gerant')
    q = DemandeGerant.query.filter_by(boutique_id=b.id)
    if not valideur:
        q = q.filter_by(demandeur=qui() or b.nom_boutique)
    return render_template('boutique/validations.html', valideur=valideur,
                           attente=[d for d in q.filter_by(statut='en_attente').order_by(DemandeGerant.date).all()],
                           historique=q.filter(DemandeGerant.statut != 'en_attente').order_by(DemandeGerant.date.desc()).limit(50).all(),
                           paiements=creances.en_attente(b.id) if valideur else [], modes=comptoir.MODES_PAIEMENT,
                           categories=MouvementCaisse.CATEGORIES, types=demandes_gerant.TYPES, resume=demandes_gerant.resume)


def _notifier_demande(d):
    notifications.envoyer_boutique(d.boutique_id, f'🙋 Demande de {d.demandeur}', demandes_gerant.resume(d),
                                   url_for('boutique.validations', _external=True), tag=f'demande-gerant-{d.id}')


@boutique_bp.route('/validations/charge', methods=['POST'])
@login_required
def demander_charge():
    b = boutique_connectee()
    d, erreur = demandes_gerant.demander_charge(b.id, request.form.get('montant'), request.form.get('categorie'),
                                                request.form.get('motif'), qui() or b.nom_boutique)
    if erreur:
        flash(erreur, 'danger')
    else:
        _notifier_demande(d)
        flash(f'Demande envoyée au gérant : {msg.fcfa(d.montant)} ({d.categorie}). Ne prenez l\'argent qu\'après sa validation.', 'info')
    return redirect(url_for('boutique.validations'))


@boutique_bp.route('/ventes/<int:commande_id>/demander-annulation', methods=['POST'])
@login_required
def demander_annulation(commande_id):
    b = boutique_connectee()
    commande = Commande.query.filter_by(id=commande_id, boutique_id=b.id).first_or_404()
    d, erreur = demandes_gerant.demander_annulation(commande, request.form.get('motif'), qui() or b.nom_boutique)
    if erreur:
        flash(erreur, 'danger')
    else:
        _notifier_demande(d)
        flash(f'Demande d\'annulation de la vente n°{commande.numero} envoyée au gérant.', 'info')
    return redirect(request.form.get('retour') or url_for('boutique.ventes_jour'))


@boutique_bp.route('/validations/<int:demande_id>/<action>', methods=['POST'])
@login_required
def traiter_demande_gerant(demande_id, action):
    from models import DemandeGerant
    d = db.session.get(DemandeGerant, demande_id)
    if not d or d.boutique_id != boutique_connectee().id or action not in ('valider', 'refuser'):
        abort(404)
    par = qui() or boutique_connectee().nom_boutique
    erreur = demandes_gerant.valider(d, par) if action == 'valider' else demandes_gerant.refuser(d, par, request.form.get('motif'))
    if erreur:
        flash(erreur, 'danger')
    elif action == 'valider':
        flash('Demande validée : ' + ('la somme est sortie de la caisse.' if d.type == 'charge'
                                      else 'la vente est annulée, le stock remis et l\'argent sorti de la caisse.'), 'success')
    else:
        flash('Demande refusée.', 'warning')
    return redirect(url_for('boutique.validations'))


# ==================== APPROVISIONNEMENT ====================

@boutique_bp.route('/approvisionnement')
@login_required
def approvisionnement():
    """Bon de réception : fournisseur, articles reçus (scan ou recherche), quantités, prix d'achat."""
    from models import Approvisionnement
    b = boutique_connectee()
    return render_template('boutique/approvisionnement.html', catalogue=comptoir.catalogue_caisse(b.id),
                           pa={a.id: a.prix_achat for a in Article.query.filter_by(boutique_id=b.id).all()},
                           fournisseurs=appro.fournisseurs(b.id), a_payer=appro.a_payer(b.id),
                           historique=Approvisionnement.query.filter_by(boutique_id=b.id)
                           .order_by(Approvisionnement.date.desc()).limit(30).all(),
                           peut_payer=peut('boutique.page_caisse'))


@boutique_bp.route('/approvisionnement', methods=['POST'])
@login_required
def approvisionner():
    d = request.get_json(silent=True) or {}
    b = boutique_connectee()
    payer = bool(d.get('payer')) and peut('boutique.page_caisse')     # sortir l'argent : droit de caisse
    bon, erreur = appro.enregistrer(b, d.get('fournisseur'), d.get('lignes'), payer, qui() or b.nom_boutique, d.get('note'))
    if erreur:
        return jsonify(success=False, message=erreur), 400
    nb = sum(l['quantite'] for l in bon.lignes)
    flash(f'Approvisionnement n°{bon.id} enregistré : {nb} article(s) ajouté(s) au stock'
          + (f', {msg.fcfa(bon.total)} payés depuis la caisse.' if bon.paye and bon.total
             else f', {msg.fcfa(bon.total)} à payer au fournisseur.' if bon.total else '.'), 'success')
    return jsonify(success=True, id=bon.id, redirect=url_for('boutique.approvisionnement'))


@boutique_bp.route('/approvisionnement/<int:bon_id>/payer', methods=['POST'])
@login_required
def payer_approvisionnement(bon_id):
    from models import Approvisionnement
    bon = Approvisionnement.query.filter_by(id=bon_id, boutique_id=boutique_connectee().id).first_or_404()
    if not peut('boutique.page_caisse'):
        flash("Seuls le gérant et le caissier peuvent sortir l'argent de la caisse.", 'danger')
    else:
        erreur = appro.payer(bon)
        flash(erreur or f'Fournisseur payé : {msg.fcfa(bon.total)} sortis de la caisse.', 'danger' if erreur else 'success')
    return redirect(url_for('boutique.approvisionnement'))


# ==================== SYNCHRONISATION MA BOUTIK ====================

@boutique_bp.route('/synchro-maboutik')
@login_required
def synchro_page():
    from models import SynchroMaBoutik
    b = boutique_connectee()
    evenements = (SynchroMaBoutik.query.filter_by(boutique_id=b.id).order_by(SynchroMaBoutik.id.desc()).limit(100).all())
    inconnus = SynchroMaBoutik.query.filter_by(boutique_id=b.id, statut='inconnu').count()
    return render_template('boutique/synchro.html', boutique=b, evenements=evenements, inconnus=inconnus,
                           cle=session.pop('cle_synchro_affichee', None),
                           url_api=url_for('client.synchro_maboutik', _external=True))


@boutique_bp.route('/synchro-maboutik/cle', methods=['POST'])
@login_required
def synchro_cle():
    import synchro_maboutik as sm
    session['cle_synchro_affichee'] = sm.nouvelle_cle(boutique_connectee())
    flash('Nouvelle clé créée : copiez-la maintenant dans les réglages de Ma Boutik (elle ne sera plus affichée).', 'success')
    return redirect(url_for('boutique.synchro_page'))


@boutique_bp.route('/code-barres/nouveau', methods=['POST'])
@login_required
def code_barre_nouveau():
    """Code interne pour un article sans code d'usine (à imprimer en étiquette)."""
    return jsonify(code=comptoir.code_interne(boutique_connectee().id))


@boutique_bp.route('/articles/<int:article_id>/en-ligne', methods=['POST'])
@login_required
def basculer_en_ligne(article_id):
    """Afficher / cacher l'article dans le catalogue en ligne (il reste vendable au comptoir)."""
    article = article_de_la_boutique(article_id)
    if article:
        article.en_ligne = not article.en_ligne
        db.session.commit()
        flash(f'« {article.nom} » ' + ('est de nouveau visible dans votre catalogue en ligne.' if article.en_ligne
              else "n'apparaît plus dans le catalogue en ligne (toujours vendable au comptoir)."), 'success')
    return redirect(request.form.get('retour') or url_for('boutique.articles'))


@boutique_bp.route('/articles_archives')
@login_required
def articles_archives():
    articles_list = Article.query.filter_by(boutique_id=current_user.id, archive=True).order_by(Article.created_at.desc()).all()
    return render_template('boutique/articles.html', articles=articles_list, archives=True)

@boutique_bp.route('/ajouter_article', methods=['GET', 'POST'])
@login_required
def ajouter_article():
    ok, limite_msg = abonnement.peut_ajouter(boutique_connectee(), 'articles')
    if not ok:
        flash(limite_msg, 'warning')
        return redirect(url_for('boutique.abonnement_page'))
    if request.method == 'POST':
        nom = (request.form.get('nom') or '').strip()
        prix = lire_prix(request.form.get('prix'))
        if not nom or prix is None:
            flash('Le nom et un prix valide sont obligatoires', 'danger')
            return redirect(url_for('boutique.ajouter_article'))

        urls, echecs = enregistrer_photos(request.files.getlist('photos'), current_user.id)

        article = Article(
            boutique_id=current_user.id,
            nom=nom,
            description=(request.form.get('description') or '').strip(),
            prix=prix,
            photos_urls=urls,
            options=lire_options_article(request.form),
        )
        enregistrer_avec_numero(article, 'numero', Article.prochain_numero)
        _lire_caisse_article(article, request.form)
        if request.form.get('video_id'):
            ok_v, limite_v = abonnement.peut_ajouter(boutique_connectee(), 'videos')
            if ok_v:
                videos.rattacher(article, request.form.get('video_id'))
            else:
                flash(limite_v + " L'article est enregistré sans la vidéo.", 'warning')
        if article.options:
            erreur = enregistrer_variantes(article, request.form, 'entree', 'Stock initial')
            if erreur:
                flash(erreur, 'warning')
        stock_initial = request.form.get('stock', type=int)
        if not article.suit_variantes and stock_initial is not None and stock_initial >= 0:
            article.stock = 0
            stock.mouvement(article, stock_initial, 'entree', note='Stock initial')
        db.session.commit()

        if request.form.get('annoncer'):
            article.annonce = nouveautes.EN_ATTENTE
            db.session.commit()
            _annoncer_et_dire(boutique_connectee())
        flash(f'Article n°{article.numero} ajouté avec succès !'
              + (f' {len(article.combinaisons())} variantes, {article.stock} en stock.' if article.suit_variantes else ''), 'success')
        if echecs:
            flash(f'{echecs} fichier(s) ignoré(s) : ce ne sont pas des images valides', 'warning')
        if article.options and len(urls) > 1:
            flash('Vous pouvez maintenant associer une photo à chaque couleur / modèle (en bas de la page).', 'info')
            return redirect(url_for('boutique.modifier_article', article_id=article.id) + '#photosChoix')
        return redirect(url_for('boutique.articles'))

    return render_template('boutique/ajouter_article.html', nb_abonnes=nouveautes.abonnes(current_user.id),
                           categories_boutique=_categories(current_user.id))

def _annoncer_et_dire(boutique):
    """Envoie l'annonce si c'est possible aujourd'hui, et explique ce qui s'est passé."""
    abonnes = nouveautes.abonnes(boutique.id)
    if not abonnes:
        flash("📣 Aucun client n'est encore abonné aux nouveautés : partagez-les par WhatsApp (page Articles). "
              "L'annonce partira aussi automatiquement aux clients qui s'abonneront d'ici là.", 'info')
        return
    if not nouveautes.annonce_possible(boutique):
        flash("📣 Une annonce est déjà partie aujourd'hui : cette nouveauté partira demain avec les suivantes "
              "(au plus une notification par jour, pour ne pas lasser vos clients).", 'info')
        return
    n, envoyes = nouveautes.annoncer(boutique)
    flash(f'📣 {n} nouveauté(s) annoncée(s) : {envoyes} client(s) prévenu(s) sur leur téléphone.', 'success')


@boutique_bp.route('/articles/<int:article_id>/annoncer', methods=['POST'])
@login_required
def annoncer_article(article_id):
    """Annoncer un article déjà en vente (retour en stock, promotion…)."""
    article = article_de_la_boutique(article_id)
    if article and not article.archive:
        article.annonce = nouveautes.EN_ATTENTE
        db.session.commit()
        _annoncer_et_dire(boutique_connectee())
    return redirect(url_for('boutique.articles') + '#annonces')


@boutique_bp.route('/nouveautes/annoncer', methods=['POST'])
@login_required
def annoncer_nouveautes():
    _annoncer_et_dire(boutique_connectee())
    return redirect(url_for('boutique.articles') + '#annonces')


def _corriger_stock(article, form):
    """Quantité changée directement sur la fiche (article sans stock par variante), tracée comme un inventaire.
    « stock_vu » = quantité affichée à l'ouverture de la page : on applique l'écart, pour ne pas
    effacer une vente faite entre-temps. Case vide ou inchangée : on ne touche à rien."""
    saisi, vu = (form.get('stock') or '').strip(), (form.get('stock_vu') or '').strip()
    if article.suit_variantes or not (saisi.isascii() and saisi.isdigit()) or saisi == vu or len(saisi) > 9:
        return
    if article.stock is None:              # début du suivi pour cet article
        article.stock = 0
        stock.mouvement(article, int(saisi), 'inventaire', note="Début du suivi (modification de l'article)")
        return
    try:
        base = int(vu)
    except ValueError:
        base = article.stock
    avant = article.stock
    stock.mouvement(article, int(saisi) - base, 'inventaire', note="Modification de l'article")
    if avant != base:
        flash(f"Le stock a bougé pendant votre modification (vente ou réception) : il est maintenant de {article.stock}.", 'warning')


@boutique_bp.route('/modifier_article/<int:article_id>', methods=['GET', 'POST'])
@login_required
def modifier_article(article_id):
    article = article_de_la_boutique(article_id)
    if not article:
        flash('Accès non autorisé', 'danger')
        return redirect(url_for('boutique.articles'))

    if request.method == 'POST':
        nom = (request.form.get('nom') or '').strip()
        prix = lire_prix(request.form.get('prix'))
        if not nom or prix is None:
            flash('Le nom et un prix valide sont obligatoires', 'danger')
            return redirect(url_for('boutique.modifier_article', article_id=article.id))

        article.nom = nom
        article.description = (request.form.get('description') or '').strip()
        article.prix = prix
        _lire_caisse_article(article, request.form)
        article.options = lire_options_article(request.form)
        erreur = enregistrer_variantes(article, request.form, 'inventaire', "Modification de l'article")
        if erreur:
            flash(erreur, 'warning')
        _corriger_stock(article, request.form)
        enregistrer_photos_choix(article, request.form)

        if request.form.get('video_id'):
            ok_v, limite_v = (True, None) if article.video_url else abonnement.peut_ajouter(boutique_connectee(), 'videos')
            if ok_v:
                videos.rattacher(article, request.form.get('video_id'))
            else:
                flash(limite_v + " La vidéo n'a pas été ajoutée.", 'warning')
        elif request.form.get('retirer_video'):
            videos.retirer(article)

        urls, echecs = enregistrer_photos(request.files.getlist('nouvelles_photos'), current_user.id)
        if urls:
            # Nouvelle liste (et non .extend) pour que SQLAlchemy détecte le changement du JSON
            article.photos_urls = list(article.photos_urls or []) + urls

        db.session.commit()
        flash('Article modifié avec succès !', 'success')
        if echecs:
            flash(f'{echecs} fichier(s) ignoré(s) : ce ne sont pas des images valides', 'warning')
        return redirect(url_for('boutique.articles'))

    return render_template('boutique/modifier_article.html', article=article, categories_boutique=_categories(current_user.id))

@boutique_bp.route('/videos', methods=['POST'])
@login_required
def envoyer_video():
    """Envoi d'une vidéo d'article (avant d'enregistrer l'article) : renvoie son numéro."""
    video, erreur = videos.enregistrer(request.files.get('video'), boutique_connectee().id, request.form.get('duree'))
    if erreur:
        return jsonify(success=False, message=erreur), 400
    return jsonify(success=True, id=video.id, url=videos.url(video), taille=video.taille)


@boutique_bp.route('/supprimer_photo/<int:article_id>/<int:photo_index>', methods=['POST'])
@login_required
def supprimer_photo(article_id, photo_index):
    article = article_de_la_boutique(article_id)
    if not article:
        flash('Accès non autorisé', 'danger')
        return redirect(url_for('boutique.articles'))

    photos = list(article.photos_urls or [])
    if 0 <= photo_index < len(photos):
        retiree = photos.pop(photo_index)
        supprimer_photo_stockee(retiree, current_user.id)
        article.photos_urls = [url for url in photos if url and url.strip()]
        if article.photos_choix:
            article.photos_choix = {o: {v: u for v, u in vals.items() if u != retiree}
                                    for o, vals in article.photos_choix.items()} or None
        db.session.commit()
        flash('Photo supprimée', 'success')
    else:
        flash('Photo introuvable', 'danger')

    return redirect(url_for('boutique.modifier_article', article_id=article_id))

@boutique_bp.route('/photo_principale/<int:article_id>/<int:photo_index>', methods=['POST'])
@login_required
def photo_principale(article_id, photo_index):
    """Place une photo en première position (celle affichée dans le catalogue)."""
    article = article_de_la_boutique(article_id)
    if not article:
        flash('Accès non autorisé', 'danger')
        return redirect(url_for('boutique.articles'))

    photos = list(article.photos_urls or [])
    if 0 < photo_index < len(photos):
        photos.insert(0, photos.pop(photo_index))
        article.photos_urls = photos
        db.session.commit()
        flash('Photo principale changée', 'success')
    return redirect(url_for('boutique.modifier_article', article_id=article_id))

@boutique_bp.route('/archiver_article/<int:article_id>', methods=['POST'])
@login_required
def archiver_article(article_id):
    article = article_de_la_boutique(article_id)
    if not article:
        flash('Accès non autorisé', 'danger')
        return redirect(url_for('boutique.articles'))

    article.archive = True
    db.session.commit()
    flash('Article archivé : il n\'est plus visible par les clients', 'warning')
    return redirect(url_for('boutique.articles'))

@boutique_bp.route('/restaurer_article/<int:article_id>', methods=['POST'])
@login_required
def restaurer_article(article_id):
    article = article_de_la_boutique(article_id)
    ok, limite_msg = abonnement.peut_ajouter(boutique_connectee(), 'articles')
    if article and not ok:
        flash(limite_msg, 'warning')
    elif article:
        article.archive = False
        db.session.commit()
        flash('Article remis en vente', 'success')
    return redirect(url_for('boutique.articles_archives'))

# ==================== GESTION DES VENDEURS ====================

@boutique_bp.route('/vendeurs')
@login_required
def vendeurs():
    vendeurs_list = Vendeur.query.filter_by(boutique_id=current_user.id).order_by(Vendeur.actif.desc(), Vendeur.prenom).all()
    return render_template('boutique/vendeurs.html', vendeurs=vendeurs_list, roles=Vendeur.ROLES)

@boutique_bp.route('/ajouter_vendeur', methods=['GET', 'POST'])
@login_required
def ajouter_vendeur():
    if request.method == 'POST':
        nom = (request.form.get('nom') or '').strip()
        prenom = (request.form.get('prenom') or '').strip()
        email = (request.form.get('email') or '').strip().lower()
        mot_de_passe = request.form.get('mot_de_passe') or ''
        role = request.form.get('role') if request.form.get('role') in Vendeur.ROLES else 'vendeur'

        if (Vendeur.query.filter(db.func.lower(Vendeur.email) == email).first()
                or Boutique.query.filter(db.func.lower(Boutique.email) == email).first()):
            flash('Cet email est déjà utilisé', 'danger')
            return redirect(url_for('boutique.ajouter_vendeur'))
        if not MDP_FORT.match(mot_de_passe):
            flash(MSG_MDP_FAIBLE, 'danger')
            return redirect(url_for('boutique.ajouter_vendeur'))

        nouveau_vendeur = Vendeur(boutique_id=current_user.id, nom=nom, prenom=prenom, email=email, role=role)
        nouveau_vendeur.set_mot_de_passe(mot_de_passe)

        db.session.add(nouveau_vendeur)
        db.session.commit()

        flash(f'Vendeur {prenom} {nom} ajouté avec succès !', 'success')
        return redirect(url_for('boutique.vendeurs'))

    return render_template('boutique/ajouter_vendeur.html', roles=Vendeur.ROLES)

@boutique_bp.route('/desactiver_vendeur/<int:vendeur_id>', methods=['POST'])
@login_required
def desactiver_vendeur(vendeur_id):
    vendeur = Vendeur.query.get_or_404(vendeur_id)

    if vendeur.boutique_id != current_user.id:
        flash('Accès non autorisé', 'danger')
        return redirect(url_for('boutique.vendeurs'))

    vendeur.actif = not vendeur.actif
    db.session.commit()
    flash(f"{vendeur.prenom} {vendeur.nom} {'réactivé' if vendeur.actif else 'désactivé : il ne peut plus se connecter'}", 'warning')
    return redirect(url_for('boutique.vendeurs'))

@boutique_bp.route('/vendeurs/<int:vendeur_id>', methods=['POST'])
@login_required
def modifier_vendeur(vendeur_id):
    """Changer le rôle, ou définir un nouveau mot de passe (oublié)."""
    vendeur = Vendeur.query.filter_by(id=vendeur_id, boutique_id=current_user.id).first_or_404()
    if request.form.get('role') in Vendeur.ROLES:
        vendeur.role = request.form['role']
        flash(f'{vendeur.prenom} est maintenant {vendeur.role_libelle.lower()}', 'success')
    mot_de_passe = request.form.get('mot_de_passe') or ''
    if mot_de_passe:
        if not MDP_FORT.match(mot_de_passe):
            flash(MSG_MDP_FAIBLE, 'danger')
            return redirect(url_for('boutique.vendeurs'))
        vendeur.set_mot_de_passe(mot_de_passe)
        flash(f'Nouveau mot de passe enregistré pour {vendeur.prenom}. Communiquez-le-lui de vive voix.', 'success')
    db.session.commit()
    return redirect(url_for('boutique.vendeurs'))

# ==================== GESTION DES COMMANDES ====================

# Les commandes en 4 onglets simples (au lieu de 8 statuts)
VUES_COMMANDES = [
    ('a_valider', 'À valider', 'fa-inbox', ['nouvelle']),
    ('a_livrer', 'À livrer', 'fa-box', ['confirmee', 'echec']),
    ('en_cours', 'En cours', 'fa-motorcycle', ['en_livraison']),
    ('terminees', 'Terminées', 'fa-circle-check', ['livree', 'retournee', 'annulee']),
]


@boutique_bp.route('/commandes')
@login_required
def commandes():
    # Par défaut : « À valider », pour traiter tout de suite celles qui arrivent.
    # Ancien paramètre ?statut=… accepté (un statut précis, ou « toutes »).
    statut = request.args.get('statut')
    vue = request.args.get('vue')
    vues = {v[0]: v for v in VUES_COMMANDES}
    if statut == 'toutes':
        vue, statuts_filtre = 'toutes', None
    elif statut in Commande.STATUTS:
        vue = next(v[0] for v in VUES_COMMANDES if statut in v[3])
        statuts_filtre = [statut]
    else:
        vue = vue if vue in vues or vue == 'toutes' else 'a_valider'
        statuts_filtre = None if vue == 'toutes' else vues[vue][3]

    requete = Commande.query.filter_by(boutique_id=current_user.id)
    if statuts_filtre:
        requete = requete.filter(Commande.statut.in_(statuts_filtre))
    commandes_list = requete.order_by(Commande.date_commande.desc()).limit(300).all()

    compteurs = dict(db.session.query(Commande.statut, db.func.count(Commande.id))
                     .filter(Commande.boutique_id == current_user.id)
                     .group_by(Commande.statut).all())
    compteurs_vues = {v[0]: sum(compteurs.get(s, 0) for s in v[3]) for v in VUES_COMMANDES}
    return render_template('boutique/commandes.html', commandes=commandes_list, vues=VUES_COMMANDES, vue_active=vue,
                           compteurs_vues=compteurs_vues, total_commandes=sum(compteurs.values()),
                           statut_actif=statut if statut in Commande.STATUTS else None, compteurs=compteurs, statuts=Commande.STATUTS,
                           livreurs=Livreur.query.filter_by(boutique_id=current_user.id, actif=True).order_by(Livreur.nom).all(),
                           liens_wa={c.id: liens_whatsapp_livraison(c) for c in commandes_list if c.statut == 'en_livraison' and c.livreur})

@boutique_bp.route('/commande_details/<int:commande_id>')
@login_required
def commande_details(commande_id):
    commande = commande_de_la_boutique(commande_id)
    if not commande:
        flash('Accès non autorisé', 'danger')
        return redirect(url_for('boutique.commandes'))

    if not commande.lu:
        commande.lu = True
        db.session.commit()

    wa_client = wa_livreur = None
    if commande.livreur and commande.code_livraison:
        wa_client, wa_livreur = liens_whatsapp_livraison(commande)
    wa_echec = msg.lien_whatsapp(commande.client_telephone, msg.echec_client(commande)) if commande.statut == 'echec' else None

    livreurs = Livreur.query.filter_by(boutique_id=current_user.id, actif=True).order_by(Livreur.nom).all()
    # Livreur proposé : celui déjà choisi, sinon le livreur attitré de la zone
    livreur_propose = commande.livreur_id or (commande.zone.livreur_id if commande.zone else None)
    return render_template('boutique/commande_details.html', a_rapporter=a_rapporter_externe(commande),
                           manques=stock.manques(commande),
                           maintenant=datetime.utcnow(), commande=commande, statuts=Commande.STATUTS,
                           discussion_non_lus=discussions.non_lus(commande.discussion, 'boutique') if commande.discussion else 0,
                           livreurs=livreurs, zones=zones_actives(), livreur_propose=livreur_propose,
                           wa_client=wa_client, wa_livreur=wa_livreur, wa_echec=wa_echec,
                           lien_suivi=msg.lien_suivi(commande),
                           gboutik_url=current_app.config['GBOUTIK_URL'])

def appliquer_zone_frais(commande, form):
    """Zone et frais de livraison choisis au moment de confier la course
    (proposés selon la zone, modifiables). Ne valide pas la transaction."""
    if commande.est_retrait or commande.statut in ('livree', 'retournee', 'annulee'):
        return
    if form.get('mode_frais') in ('livreur_garde', 'boutique_collecte'):
        commande.mode_frais = form['mode_frais']
    if 'frais_livraison' not in form:
        return
    zone = Zone.query.filter_by(id=form.get('zone_id', type=int), boutique_id=commande.boutique_id).first()
    if zone and not zone.est_retrait:
        commande.zone = zone
    frais = lire_prix(form.get('frais_livraison'))
    if frais is None:
        frais = commande.zone.frais if commande.zone else (commande.frais_livraison or 0)
    commande.frais_livraison = frais
    commande.recalculer_total()


@boutique_bp.route('/commande/<int:commande_id>/frais', methods=['POST'])
@login_required
def changer_frais_commande(commande_id):
    commande = commande_de_la_boutique(commande_id)
    frais = lire_prix(request.form.get('frais_livraison'))
    if commande and frais is not None and commande.statut not in ('livree', 'retournee'):
        commande.frais_livraison = frais
        commande.recalculer_total()
        db.session.commit()
        flash(f'Frais de livraison : {msg.fcfa(frais)} · total {msg.fcfa(commande.total)}', 'success')
    return redirect(url_for('boutique.commande_details', commande_id=commande_id) + '#livraison')

@boutique_bp.route('/commande/<int:commande_id>/zone', methods=['POST'])
@login_required
def changer_zone_commande(commande_id):
    commande = commande_de_la_boutique(commande_id)
    if commande:
        commande.zone = Zone.query.filter_by(id=request.form.get('zone_id', type=int),
                                             boutique_id=current_user.id).first()
        if commande.statut not in ('livree', 'retournee'):  # le tarif de la zone s'applique
            commande.frais_livraison = commande.zone.frais if commande.zone else 0
            commande.recalculer_total()
        db.session.commit()
    return redirect(url_for('boutique.commande_details', commande_id=commande_id) + '#livraison')

@boutique_bp.route('/nouvelle_commande', methods=['GET', 'POST'])
@login_required
def nouvelle_commande():
    """Commande saisie par la boutique : client d'un live TikTok, d'un appel, de Facebook…"""
    catalogue = (Article.query.filter_by(boutique_id=current_user.id, archive=False)
                 .order_by(Article.numero).all())

    if request.method == 'POST':
        f = request.form
        lignes = []
        par_id = {a.id: a for a in catalogue}
        reserves_stock = None
        choix_lignes = f.getlist('article_choix') or [''] * len(f.getlist('article_id'))
        for article_id, qte, choix_texte in zip(f.getlist('article_id'), f.getlist('quantite'), choix_lignes):
            article = par_id.get(int(article_id)) if article_id.isdigit() else None
            quantite = int(qte) if qte.isdigit() else 0
            if article and quantite > 0:
                # « Taille=M|Couleur=Rouge » envoyé par la page
                choisis = dict(p.split('=', 1) for p in (choix_texte or '').split('|') if '=' in p)
                try:
                    choix, cle = article.choisir(choisis)
                except ValueError as e:
                    flash(f'« {article.nom} » : {e}', 'danger')
                    return render_template('boutique/nouvelle_commande.html', catalogue=catalogue,
                                           sources=Commande.SOURCES, zones=zones_actives(), form=f,
                                           index_quartiers=index_quartiers(zones_actives()), creneaux=creneaux_disponibles() + [CRENEAU_AUTRE],
                                           livreurs=Livreur.query.filter_by(boutique_id=current_user.id, actif=True).order_by(Livreur.nom).all())
                if reserves_stock is None:
                    reserves_stock = stock.reserves(current_user.id)
                dispo = stock.disponible(article, cle, reserves_stock)
                if dispo is not None and quantite > dispo:
                    flash(f"Attention : « {article.nom}{f' ({choix})' if choix else ''} » : seulement {max(dispo, 0)} disponible(s) "
                          "(stock moins les commandes en cours). Vérifiez avant de livrer.", 'warning')
                photos_art = [p for p in (article.photos_urls or []) if p]
                index_photo = next((i for o, v in (cle and article.choix_de_cle(cle) or {}).items()
                                    for i in [article.photos_valeurs().get(o, {}).get(v)] if i is not None), 0)
                lignes.append({'nom': article.nom + (f' ({choix})' if choix else ''), 'options': choix or None,
                               'variante': cle,
                               'prix': article.prix_de(cle), 'quantite': quantite, 'article_id': article.id,
                               'numero': article.numero,
                               'boutique_id': current_user.id, 'photo': photos_art[index_photo] if photos_art else None})
        # Articles hors catalogue (montrés en live mais pas encore en ligne)
        for nom, prix, qte in zip(f.getlist('libre_nom'), f.getlist('libre_prix'), f.getlist('libre_quantite')):
            prix = lire_prix(prix)
            quantite = int(qte) if qte.isdigit() else 0
            if nom.strip() and prix is not None and quantite > 0:
                lignes.append({'nom': nom.strip(), 'prix': prix, 'quantite': quantite,
                               'boutique_id': current_user.id, 'photo': None})

        client_nom = (f.get('client_nom') or '').strip()
        client_telephone = (f.get('client_telephone') or '').strip()
        client_adresse = (f.get('client_adresse') or '').strip()
        if f.get('mode_reception') == 'retrait':
            client_adresse = 'Retrait en boutique' + (f' ({current_user.adresse})' if current_user.adresse else '')
        if not lignes or not client_nom or not client_telephone or not client_adresse:
            flash('Client (nom, téléphone, adresse) et au moins un article sont obligatoires', 'danger')
            return render_template('boutique/nouvelle_commande.html', catalogue=catalogue,
                                   sources=Commande.SOURCES, zones=zones_actives(), form=f,
                                   index_quartiers=index_quartiers(zones_actives()), creneaux=creneaux_disponibles() + [CRENEAU_AUTRE],
                                   livreurs=Livreur.query.filter_by(boutique_id=current_user.id, actif=True).order_by(Livreur.nom).all())

        sous_total_lignes = sum(l['prix'] * l['quantite'] for l in lignes)
        promo, code_promo, remise, erreur_promo = promos.meilleure_reduction(
            boutique_connectee(), client_telephone, sous_total_lignes, f.get('code_promo'), sum(l['quantite'] for l in lignes))
        if erreur_promo:
            flash(erreur_promo + ' La commande a été enregistrée sans réduction.', 'warning')
        zone = Zone.query.filter_by(id=f.get('zone_id', type=int), boutique_id=current_user.id).first()
        if f.get('mode_reception') == 'retrait':
            zone = zone_retrait_boutique(boutique_connectee())
        elif not zone:
            zone, _ = zone_pour_adresse(client_adresse, zones_actives())
        frais = lire_prix(f.get('frais_livraison'))
        if frais is None:
            frais = zone.frais if zone else 0
        if f.get('mode_reception') == 'retrait':
            frais = 0
        commande = Commande(
            boutique_id=current_user.id,
            client_nom=client_nom,
            client_telephone=client_telephone,
            client_adresse=client_adresse,
            instructions=(f.get('instructions') or '').strip() or None,
            articles_json=lignes,
            total=sous_total_lignes - remise + frais,
            code_promo=code_promo,
            remise=remise,
            frais_livraison=frais,
            statut='confirmee',  # la boutique l'a prise elle-même : déjà confirmée
            source=f.get('source') if f.get('source') in Commande.SOURCES else 'autre',
            zone=zone,
            creneau=lire_creneau(f)[0],
            saisie_par=qui(),
            lu=True,
        )
        enregistrer_avec_numero(commande, 'numero_commande', Commande.prochain_numero)
        if promo:
            promos.consommer(promo)
            db.session.commit()
        livreur = None if f.get('mode_reception') == 'retrait' else Livreur.query.filter_by(id=f.get('livreur_id', type=int), boutique_id=current_user.id, actif=True).first()
        if livreur:
            confier_au_livreur(commande, livreur)
            commande.confirmee_par = qui()
            db.session.commit()
            flash(f'Commande n°{commande.numero} enregistrée et en livraison avec {livreur.nom}. '
                  'Prévenez le client et le livreur, puis imprimez la facture.', 'success')
        else:
            flash(f'Commande n°{commande.numero} enregistrée. Confirmez-la en choisissant un livreur.', 'success')
        return redirect(url_for('boutique.commande_details', commande_id=commande.id) + '#livraison')

    return render_template('boutique/nouvelle_commande.html', catalogue=catalogue,
                           sources=Commande.SOURCES, zones=zones_actives(), form=request.args,
                           index_quartiers=index_quartiers(zones_actives()), creneaux=creneaux_disponibles() + [CRENEAU_AUTRE],
                           livreurs=Livreur.query.filter_by(boutique_id=current_user.id, actif=True).order_by(Livreur.nom).all())

@boutique_bp.route('/commande/<int:commande_id>/valider', methods=['POST'])
@login_required
def valider_commande_boutique(commande_id):
    """Étape 1 : la boutique valide la commande (le client est prévenu dans la messagerie)."""
    commande = commande_de_la_boutique(commande_id)
    if not commande:
        return redirect(url_for('boutique.commandes'))
    if commande.statut == 'nouvelle':
        appliquer_zone_frais(commande, request.form)
        stock.changer_statut(commande, 'confirmee')
        commande.confirmee_par = qui()
        commande.lu = True
        db.session.commit()
        discussions.poster(discussions.discussion_commande(commande), 'boutique',
                           getattr(current_user, 'nom_utilisateur', None) or current_user.nom_boutique,
                           {'type': 'texte', 'texte': msg.retrait_confirmation_courte(commande) if commande.est_retrait
                            else f'✅ Votre commande n°{commande.numero} est validée. Nous préparons la livraison.'}, {})
        flash(f'Commande n°{commande.numero} validée. ' + ("Le client est invité à passer la récupérer." if commande.est_retrait
              else "Étape suivante : proposez-la aux livreurs disponibles ou choisissez un livreur."), 'success')
    return redirect(url_for('boutique.commande_details', commande_id=commande.id))


@boutique_bp.route('/commande/<int:commande_id>/proposer', methods=['POST'])
@login_required
def proposer_aux_livreurs(commande_id):
    """Étape 2 : la course est proposée aux livreurs disponibles ; le premier qui accepte la prend."""
    commande = commande_de_la_boutique(commande_id)
    if not commande:
        return redirect(url_for('boutique.commandes'))
    if commande.statut == 'nouvelle':
        stock.changer_statut(commande, 'confirmee')
        commande.confirmee_par = qui()
    if commande.statut not in ('confirmee', 'echec') or commande.est_retrait:
        flash("Cette commande ne peut pas être proposée aux livreurs.", 'warning')
        return redirect(url_for('boutique.commande_details', commande_id=commande.id))
    if request.form.get('annuler'):
        commande.proposee_at = None
        db.session.commit()
        flash('Proposition retirée : choisissez vous-même un livreur.', 'warning')
        return redirect(url_for('boutique.commande_details', commande_id=commande.id))
    appliquer_zone_frais(commande, request.form)
    commande.proposee_at = datetime.utcnow()
    commande.lu = True
    db.session.commit()
    livreurs = Livreur.query.filter_by(boutique_id=current_user.id, actif=True, externe=False).all()
    if not livreurs:
        commande.proposee_at = None
        db.session.commit()
        flash("Aucun livreur avec l'application : confiez la commande à un livreur externe ou au client (retrait à la boutique).", 'warning')
        return redirect(url_for('boutique.commande_details', commande_id=commande.id))
    disponibles = [l for l in livreurs if l.disponible] or livreurs
    for l in disponibles:
        notifications.envoyer_livreur(
            l, f'📣 Course disponible n°{commande.numero}',
            f"{commande.zone.nom + ' · ' if commande.zone else ''}{commande.client_adresse} · "
            f"{msg.fcfa(commande.total)} — touchez pour l'accepter",
            url_for('client.espace_livreur', code=l.code_acces), tag=f'proposition-{commande.id}')
    flash(f'Course n°{commande.numero} proposée à {len(disponibles)} livreur(s) '
          f'{"disponible(s)" if any(l.disponible for l in livreurs) else ""}. Le premier qui accepte passe la récupérer.', 'success')
    return redirect(url_for('boutique.commande_details', commande_id=commande.id))


def zone_retrait_boutique(boutique):
    """Zone « Retrait en boutique » (créée si besoin, gratuite)."""
    zone = boutique.zone_retrait
    if zone is None:
        zone = Zone(boutique_id=boutique.id, nom='Retrait en boutique', frais=0, quartiers='Le client vient récupérer sa commande')
        db.session.add(zone)
        db.session.flush()
    return zone


@boutique_bp.route('/commande/<int:commande_id>/mode', methods=['POST'])
@login_required
def changer_mode_reception(commande_id):
    """Le client passe à la boutique, ou il est livré (adresse + zone)."""
    commande = commande_de_la_boutique(commande_id)
    if not commande or commande.statut not in ('nouvelle', 'confirmee', 'echec'):
        flash("Le mode de réception ne peut plus être changé pour cette commande.", 'warning')
        return redirect(url_for('boutique.commande_details', commande_id=commande_id))
    b = boutique_connectee()
    if request.form.get('mode') == 'retrait':
        if not commande.est_retrait and not commande.client_adresse.startswith('Retrait en boutique'):
            # On garde l'adresse, la zone et la position : si le client veut finalement être livré
            commande.livraison_avant_retrait = {'adresse': commande.client_adresse, 'zone_id': commande.zone_id,
                                                'lat': commande.latitude, 'lng': commande.longitude}
        commande.zone = zone_retrait_boutique(b)
        commande.frais_livraison = 0
        commande.client_adresse = 'Retrait en boutique' + (f' ({b.adresse})' if b.adresse else '')
        commande.latitude = commande.longitude = None
        commande.proposee_at = None
        if commande.statut == 'echec':
            commande.statut = 'confirmee'
        message = 'Le client passe récupérer sa commande à la boutique.'
    else:
        avant = (commande.livraison_avant_retrait or {}) if commande.est_retrait else {}
        adresse = (request.form.get('client_adresse') or '').strip() or avant.get('adresse') or ''
        if commande.est_retrait and not adresse:
            flash("Indiquez l'adresse de livraison du client.", 'danger')
            return redirect(url_for('boutique.commande_details', commande_id=commande_id))
        if commande.est_retrait and adresse == avant.get('adresse') and avant.get('lat') is not None:
            commande.latitude, commande.longitude = avant['lat'], avant['lng']   # même adresse : on remet sa position GPS
        if adresse:
            commande.client_adresse = adresse[:500]
        commande.livraison_avant_retrait = None
        zone = Zone.query.filter_by(id=request.form.get('zone_id', type=int), boutique_id=b.id, active=True).first()
        if zone is None or zone.est_retrait:
            zone, _ = zone_pour_adresse(commande.client_adresse, [z for z in zones_actives() if not z.est_retrait])
        commande.zone = zone
        commande.frais_livraison = zone.frais if zone else 0
        message = 'Commande à livrer' + (f' (zone {zone.nom})' if zone else '') + ' : choisissez le livreur.'
    commande.recalculer_total()
    db.session.commit()
    flash(message, 'success')
    return redirect(url_for('boutique.commande_details', commande_id=commande.id))


@boutique_bp.route('/commande/<int:commande_id>/attribuer', methods=['POST'])
@login_required
def attribuer_livreur(commande_id):
    commande = commande_de_la_boutique(commande_id)
    if request.form.get('livreur_id') == 'nouveau_externe' and commande:
        nom = (request.form.get('externe_nom') or '').strip()[:100]
        telephone = (request.form.get('externe_telephone') or '').strip()[:50]
        if not nom or not telephone_valide(telephone):
            flash('Indiquez le nom ET le numéro de téléphone du livreur externe', 'danger')
            return redirect(url_for('boutique.commande_details', commande_id=commande_id))
        livreur = Livreur(boutique_id=current_user.id, nom=nom, externe=True, telephone=telephone)
        db.session.add(livreur)
        db.session.flush()
    else:
        livreur = Livreur.query.filter_by(id=request.form.get('livreur_id', type=int),
                                          boutique_id=current_user.id, actif=True).first()
        if livreur and livreur.externe and not telephone_valide(livreur.telephone):
            # Ancien livreur externe enregistré sans numéro : on le complète maintenant
            telephone = (request.form.get('externe_tel_existant') or '').strip()[:50]
            if not telephone_valide(telephone):
                flash(f'Indiquez le numéro de téléphone de {livreur.nom}', 'danger')
                return redirect(url_for('boutique.commande_details', commande_id=commande_id))
            livreur.telephone = telephone
    if not commande or not livreur:
        flash('Choisissez un livreur', 'danger')
        return redirect(url_for('boutique.commande_details', commande_id=commande_id))
    if commande.statut in ('livree', 'retournee', 'annulee'):
        flash(f'La commande n°{commande.numero} est déjà {commande.statut_libelle.lower()}', 'warning')
        return redirect(url_for('boutique.commande_details', commande_id=commande_id))

    deja_en_route = commande.statut == 'en_livraison'
    relance = commande.statut == 'echec'
    appliquer_zone_frais(commande, request.form)
    confier_au_livreur(commande, livreur)
    heure = (request.form.get('heure_depart') or '').strip()
    if heure:
        try:
            h, m = (int(x) for x in heure.split(':')[:2])
            depart = datetime.utcnow().replace(hour=h, minute=m, second=0, microsecond=0)
            if depart <= datetime.utcnow():
                commande.date_depart = depart
        except ValueError:
            pass
    if not deja_en_route and not relance:
        commande.confirmee_par = qui()
    db.session.commit()
    if not livreur.externe:
        notifications.envoyer_livreur(livreur, f'🛵 Nouvelle course n°{commande.numero}',
                                      f'{commande.client_nom} · {commande.client_adresse} · {msg.fcfa(commande.total)}',
                                      url_for('client.espace_livreur', code=livreur.code_acces), tag=f'course-{commande.id}')
    flash((f'Commande n°{commande.numero} confiée à {livreur.nom}.' if deja_en_route
           else f'Livraison n°{commande.numero} relancée avec {livreur.nom} (tentative {commande.tentatives}).' if relance
           else f'Commande n°{commande.numero} confirmée et en livraison avec {livreur.nom}.')
          + f' Livraison {msg.fcfa(commande.frais_livraison or 0)}, à encaisser {msg.fcfa(commande.total)}.'
          + ' Étape suivante : prévenez le client et envoyez la course au livreur (boutons WhatsApp).', 'success')
    return redirect(url_for('boutique.commande_details', commande_id=commande.id) + '#livraison')

@boutique_bp.route('/commande/<int:commande_id>/imprimer')
@login_required
def imprimer_commande(commande_id):
    commande = commande_de_la_boutique(commande_id)
    if not commande:
        return redirect(url_for('boutique.commandes'))
    format_papier = '80' if request.args.get('format') == '80' else 'a4'
    return render_template('boutique/imprimer_commande.html', commande=commande, boutique=current_user,
                           format_papier=format_papier, fcfa=msg.fcfa)

def a_rapporter_externe(commande):
    """Ce que le livreur rapporte à la boutique : les articles s'il garde sa course,
    tout sinon (la caisse enregistre la même chose)."""
    if not commande.livreur:
        return 0
    return caisse.a_remettre(commande)


@boutique_bp.route('/commande/<int:commande_id>/mode-frais', methods=['POST'])
@login_required
def changer_mode_frais(commande_id):
    """Le livreur garde ses frais, ou il rapporte tout et la boutique le paie après."""
    commande = commande_de_la_boutique(commande_id)
    mode = request.form.get('mode_frais')
    if not commande or mode not in ('livreur_garde', 'boutique_collecte'):
        return redirect(url_for('boutique.commandes'))
    if commande.reglee and commande.statut in ('livree', 'retournee'):
        flash("L'argent de cette commande est déjà en caisse : le choix des frais ne peut plus changer.", 'warning')
        return redirect(url_for('boutique.commande_details', commande_id=commande.id) + '#livraison')
    if commande.statut in ('livree', 'retournee') and not commande.garde_frais and commande.frais_payes:
        flash(f"Les frais ({msg.fcfa(commande.frais_livraison or 0)}) ont déjà été payés au livreur : le choix ne peut plus changer.", 'warning')
        return redirect(url_for('boutique.commande_details', commande_id=commande.id) + '#livraison')
    commande.mode_frais = mode
    if commande.statut in ('livree', 'retournee') and commande.livree_par_livreur:
        commande.frais_payes = commande.garde_frais
    db.session.commit()
    flash(f'{commande.livreur.nom if commande.livreur else "Le livreur"} '
          + (f'garde ses frais ({msg.fcfa(commande.frais_livraison or 0)}) : il rapporte {msg.fcfa(caisse.a_remettre(commande))}.'
             if commande.garde_frais else
             f'rapporte tout ({msg.fcfa(commande.total)}) : vous lui payez ensuite ses {msg.fcfa(commande.frais_livraison or 0)} de frais.'),
          'success')
    return redirect(url_for('boutique.commande_details', commande_id=commande.id) + '#livraison')


@boutique_bp.route('/commande/<int:commande_id>/versement', methods=['POST'])
@login_required
def versement_commande(commande_id):
    """Le livreur remet l'argent de CETTE commande (depuis la fiche commande)."""
    commande = commande_de_la_boutique(commande_id)
    if commande and commande.statut in ('livree', 'retournee') and commande.livree_par_livreur and not commande.reglee:
        montant = caisse.enregistrer_versement(commande.livreur, [commande])
        paye = 0
        if request.form.get('payer_frais') and commande.frais_a_payer_livreur:
            paye = caisse.payer_livreur(commande.livreur, [commande])
        db.session.commit()
        flash(f'{msg.fcfa(montant)} remis par {commande.livreur.nom} : entrés en caisse.'
              + (f' {msg.fcfa(paye)} de frais payés au livreur.' if paye else ''), 'success')
    return redirect(url_for('boutique.commande_details', commande_id=commande_id) + '#livraison')


@boutique_bp.route('/commande/<int:commande_id>/payer-frais', methods=['POST'])
@login_required
def payer_frais_commande(commande_id):
    """Payer au livreur ses frais de livraison pour CETTE commande (il avait tout rapporté)."""
    commande = commande_de_la_boutique(commande_id)
    if commande and commande.frais_a_payer_livreur:
        paye = caisse.payer_livreur(commande.livreur, [commande])
        db.session.commit()
        flash(f'{msg.fcfa(paye)} de frais de livraison payés à {commande.livreur.nom} (sortie de caisse).', 'success')
    return redirect(url_for('boutique.commande_details', commande_id=commande_id) + '#livraison')


@boutique_bp.route('/commande/<int:commande_id>/bon-course')
@login_required
def bon_course(commande_id):
    """Petit bon remis au livreur externe : où livrer, combien encaisser, combien rapporter."""
    commande = commande_de_la_boutique(commande_id)
    if not commande or not commande.livreur:
        return redirect(url_for('boutique.commandes'))
    return render_template('boutique/bon_course.html', c=commande, boutique=current_user, fcfa=msg.fcfa,
                           a_rapporter=a_rapporter_externe(commande))

# ==================== LIVREURS ====================

@boutique_bp.route('/livreurs', methods=['GET', 'POST'])
@login_required
def livreurs():
    if request.method == 'POST':
        nom = (request.form.get('nom') or '').strip()
        telephone = (request.form.get('telephone') or '').strip()
        externe = bool(request.form.get('externe'))
        if not nom or not telephone_valide(telephone):
            flash('Nom et numéro de téléphone valides obligatoires', 'danger')
        else:
            db.session.add(Livreur(boutique_id=current_user.id, nom=nom, telephone=telephone, externe=externe))
            db.session.commit()
            flash(f"Livreur {nom} ajouté" + (" (externe : vous gérez ses livraisons depuis la boutique)" if externe else ''), 'success')
        return redirect(url_for('boutique.livreurs'))

    liste = Livreur.query.filter_by(boutique_id=current_user.id).order_by(Livreur.actif.desc(), Livreur.nom).all()
    en_cours = dict(db.session.query(Commande.livreur_id, db.func.count(Commande.id))
                    .filter(Commande.boutique_id == current_user.id, Commande.statut == 'en_livraison')
                    .group_by(Commande.livreur_id).all())
    zones = Zone.query.filter_by(boutique_id=current_user.id).order_by(Zone.active.desc(), Zone.nom).all()
    return render_template('boutique/livreurs.html', livreurs=liste, en_cours=en_cours, zones=zones,
                           livreurs_actifs=[l for l in liste if l.actif])

def telephone_valide(numero):
    return sum(ch.isdigit() for ch in (numero or '')) >= 8


@boutique_bp.route('/livreurs/<int:livreur_id>/modifier', methods=['POST'])
@login_required
def modifier_livreur(livreur_id):
    livreur = Livreur.query.filter_by(id=livreur_id, boutique_id=current_user.id).first_or_404()
    nom = (request.form.get('nom') or '').strip()[:100]
    telephone = (request.form.get('telephone') or '').strip()[:50]
    if not nom or not telephone_valide(telephone):
        flash('Nom et numéro de téléphone valides obligatoires', 'danger')
    else:
        livreur.nom, livreur.telephone = nom, telephone
        db.session.commit()
        flash(f'{nom} : informations enregistrées', 'success')
    return redirect(url_for('boutique.livreurs'))


@boutique_bp.route('/livreurs/<int:livreur_id>/basculer', methods=['POST'])
@login_required
def basculer_livreur(livreur_id):
    livreur = Livreur.query.filter_by(id=livreur_id, boutique_id=current_user.id).first_or_404()
    livreur.actif = not livreur.actif
    db.session.commit()
    flash(f"{livreur.nom} {'réactivé' if livreur.actif else 'désactivé'}", 'success')
    return redirect(url_for('boutique.livreurs'))

@boutique_bp.route('/commande/<int:commande_id>/statut', methods=['POST'])
@login_required
def changer_statut_commande(commande_id):
    commande = commande_de_la_boutique(commande_id)
    if not commande:
        flash('Accès non autorisé', 'danger')
        return redirect(url_for('boutique.commandes'))

    statut = request.form.get('statut')
    # Page restée ouverte : la commande a changé entre-temps (ex. le livreur l'a marquée livrée)
    depuis = request.form.get('depuis')
    if depuis and depuis != commande.statut:
        flash(f"La commande n°{commande.numero} a changé entre-temps : elle est maintenant « {commande.statut_libelle} ». "
              "Rien n'a été modifié, vérifiez ci-dessous.", 'warning')
        return redirect(url_for('boutique.commande_details', commande_id=commande.id))
    refus = stock.refus_transition(commande, statut) if statut in Commande.STATUTS and statut != 'retournee' else None
    if commande.source == 'comptoir' and statut != commande.statut and not peut('boutique.annuler_vente'):
        refus = "Une vente au comptoir ne peut être annulée que par le gérant ou le caissier (Ventes du jour)."
    elif commande.source == 'comptoir' and statut not in ('annulee', commande.statut):
        refus = "Une vente au comptoir est déjà payée et remise : elle peut seulement être annulée, ou faire l'objet d'un retour."
    if refus:
        flash(refus, 'danger')
        return redirect(url_for('boutique.commande_details', commande_id=commande.id))
    if statut in Commande.STATUTS and statut != 'retournee':  # « retournée » passe par un retour
        if statut == 'livree' and commande.statut != 'livree':
            # Remise par la boutique (retrait sur place, ou la boutique a livré elle-même) :
            # l'argent est encaissé en boutique, pas chez le livreur.
            par_boutique = request.form.get('par') == 'boutique' or commande.est_retrait or not commande.livreur_id
            commande.livre_par = 'boutique' if par_boutique else None
        stock.changer_statut(commande, statut)
        commande.lu = True
        verse = 0
        droits_caisse = peut('boutique.versement_commande')
        if statut == 'livree' and request.form.get('argent_remis') and commande.livree_par_livreur and not droits_caisse:
            flash("L'argent n'est pas encore entré en caisse : le gérant ou le caissier l'enregistrera (Caisse ou fiche commande).", 'info')
        if statut == 'livree' and request.form.get('argent_remis') and droits_caisse and commande.livree_par_livreur and not commande.reglee:
            # Livreur revenu avec l'argent : il entre en caisse tout de suite
            verse = caisse.enregistrer_versement(commande.livreur, [commande])
            if request.form.get('payer_frais') and commande.frais_a_payer_livreur and peut('boutique.payer_frais_commande'):
                verse -= caisse.payer_livreur(commande.livreur, [commande])
        if statut == 'echec':
            commande.date_echec = datetime.utcnow()
            commande.motif_echec = (request.form.get('motif') or 'Non livrée')[:200]
        db.session.commit()
        if statut == 'livree':
            flash(f'Commande n°{commande.numero} : {commande.statut_libelle}.'
                  + (f' {msg.fcfa(verse)} ajoutés à la caisse.' if verse else '')
                  + ' Vous pouvez imprimer le reçu (tampon PAYÉ).', 'success')
            return redirect(url_for('boutique.commande_details', commande_id=commande.id))
        flash(f'Commande n°{commande.numero} : {commande.statut_libelle}', 'success')
    return redirect(request.referrer or url_for('boutique.commandes'))

@boutique_bp.route('/envoyer_confirmation_client/<int:commande_id>')
@login_required
def envoyer_confirmation_client(commande_id):
    commande = commande_de_la_boutique(commande_id)
    if not commande:
        flash('Accès non autorisé', 'danger')
        return redirect(url_for('boutique.commandes'))

    # Envoyer la confirmation fait passer une commande nouvelle à "confirmée"
    if commande.statut == 'nouvelle':
        stock.changer_statut(commande, 'confirmee')
        commande.confirmee_par = qui()
        db.session.commit()
        # La confirmation part aussi dans la messagerie LivraPlus (le téléphone du client sonne s'il a activé l'alerte)
        discussions.poster(discussions.discussion_commande(commande), 'boutique',
                           getattr(current_user, 'nom_utilisateur', None) or current_user.nom_boutique,
                           {'type': 'texte', 'texte': msg.retrait_confirmation_courte(commande) if commande.est_retrait
                            else f'✅ Votre commande n°{commande.numero} est confirmée et en préparation.'}, {})

    return redirect(msg.lien_whatsapp(commande.client_telephone, msg.confirmation_client(commande)))

@boutique_bp.route('/modifier_whatsapp', methods=['POST'])
@login_required
def modifier_whatsapp():
    whatsapp = (request.form.get('whatsapp') or '').strip()
    if whatsapp:
        current_user.whatsapp = whatsapp
        db.session.commit()
        flash('Numéro WhatsApp mis à jour !', 'success')
    else:
        flash('Numéro invalide', 'danger')
    return redirect(url_for('boutique.dashboard'))

# ==================== ZONES DE LIVRAISON ====================

@boutique_bp.route('/zones', methods=['POST'])
@login_required
def ajouter_zone():
    nom = (request.form.get('nom') or '').strip()
    if not nom:
        flash('Donnez un nom à la zone', 'danger')
    else:
        livreur = Livreur.query.filter_by(id=request.form.get('livreur_id', type=int), boutique_id=current_user.id).first()
        db.session.add(Zone(boutique_id=current_user.id, nom=nom, frais=lire_prix(request.form.get('frais')) or 0,
                            quartiers=(request.form.get('quartiers') or '').strip() or None, livreur=livreur))
        db.session.commit()
        flash(f'Zone « {nom} » créée', 'success')
    return redirect(url_for('boutique.livreurs') + '#zones')

@boutique_bp.route('/zones/<int:zone_id>', methods=['POST'])
@login_required
def modifier_zone(zone_id):
    zone = Zone.query.filter_by(id=zone_id, boutique_id=current_user.id).first_or_404()
    if 'active' in request.form:
        zone.active = request.form.get('active') == '1'
    else:
        zone.nom = (request.form.get('nom') or zone.nom).strip()
        zone.quartiers = (request.form.get('quartiers') or '').strip() or None
        zone.frais = lire_prix(request.form.get('frais')) or 0
        zone.livreur = Livreur.query.filter_by(id=request.form.get('livreur_id', type=int),
                                               boutique_id=current_user.id).first()
    db.session.commit()
    flash(f'Zone « {zone.nom} » mise à jour', 'success')
    return redirect(url_for('boutique.livreurs') + '#zones')

# ==================== HISTORIQUE ====================

def _bornes(du_txt, au_txt):
    """Période « du… au… » avec ou sans heure : (début inclus, fin exclue), chacune None si absente.
    Sans heure, la fin couvre toute la journée ; avec heure, la minute indiquée est comprise."""
    def lire(v):
        for fmt, avec_heure in (('%Y-%m-%dT%H:%M', True), ('%Y-%m-%d', False)):
            try:
                return datetime.strptime((v or '').strip(), fmt), avec_heure
            except ValueError:
                pass
        return None, False
    du, _ = lire(du_txt)
    au, heure = lire(au_txt)
    if au is not None:
        au = au + (timedelta(minutes=1) if heure else timedelta(days=1))
    return du, au


def _lire_date(valeur):
    try:
        return datetime.strptime(valeur or '', '%Y-%m-%d')
    except ValueError:
        return None


def _filtrer_historique(args):
    requete = Commande.query.filter_by(boutique_id=current_user.id)
    du, au = _bornes(args.get('du'), args.get('au'))
    if du:
        requete = requete.filter(Commande.date_commande >= du)
    if au:
        requete = requete.filter(Commande.date_commande < au)
    if args.get('statut') in Commande.STATUTS:
        requete = requete.filter_by(statut=args['statut'])
    if args.get('source') in Commande.SOURCES:
        requete = requete.filter_by(source=args['source'])
    if args.get('livreur', type=int):
        requete = requete.filter_by(livreur_id=args.get('livreur', type=int))
    if args.get('zone', type=int):
        requete = requete.filter_by(zone_id=args.get('zone', type=int))
    q = (args.get('q') or '').strip()
    if q:
        motif = f'%{q}%'
        requete = requete.filter(db.or_(Commande.client_nom.ilike(motif), Commande.client_telephone.ilike(motif),
                                        Commande.client_adresse.ilike(motif)))
    return requete.order_by(Commande.date_commande.desc())


def _resume_historique(commandes_list):
    livrees = [c for c in commandes_list if c.statut == 'livree']
    return {
        'nombre': len(commandes_list),
        'livrees': len(livrees),
        'en_livraison': sum(c.statut == 'en_livraison' for c in commandes_list),
        'annulees': sum(c.statut == 'annulee' for c in commandes_list),
        'montant_livre': sum(c.total for c in livrees),
        'frais_livraison': sum(c.frais_livraison or 0 for c in livrees),
    }


@boutique_bp.route('/historique')
@login_required
def historique():
    commandes_list = _filtrer_historique(request.args).all()
    livrees = [c for c in commandes_list if c.statut == 'livree']
    resume = _resume_historique(commandes_list)
    # Bilan par livreur : commandes livrées et montant encaissé
    par_livreur = {}
    for c in livrees:
        nom = c.livreur.nom if c.livreur else 'Sans livreur'
        n, m = par_livreur.get(nom, (0, 0))
        par_livreur[nom] = (n + 1, m + c.total)
    return render_template('boutique/historique.html', commandes=commandes_list, resume=resume,
                           par_livreur=sorted(par_livreur.items(), key=lambda x: -x[1][1]),
                           livreurs=Livreur.query.filter_by(boutique_id=current_user.id).order_by(Livreur.nom).all(),
                           zones=Zone.query.filter_by(boutique_id=current_user.id).order_by(Zone.nom).all(),
                           statuts=Commande.STATUTS, sources=Commande.SOURCES, f=request.args, fcfa=msg.fcfa)

@boutique_bp.route('/historique.pdf')
@login_required
def historique_pdf():
    import export_pdf   # chargé seulement quand on télécharge
    a = request.args
    commandes_list = _filtrer_historique(a).all()
    du, fin = _bornes(a.get('du'), a.get('au'))
    f = '%d/%m/%Y %H:%M'
    criteres = [f'du {du.strftime(f)}' if du else 'depuis le début',
                f"au {((fin - timedelta(minutes=1)) if fin else datetime.utcnow()).strftime(f)}"]
    if a.get('statut') in Commande.STATUTS:
        criteres.append('statut : ' + Commande.STATUTS[a['statut']][0])
    if a.get('source') in Commande.SOURCES:
        criteres.append('provenance : ' + Commande.SOURCES[a['source']])
    for modele, cle in ((Livreur, 'livreur'), (Zone, 'zone')):
        if a.get(cle, type=int):
            x = modele.query.filter_by(id=a.get(cle, type=int), boutique_id=current_user.id).first()
            criteres.append(f"{cle} : {x.nom if x else '?'}")
    if (a.get('q') or '').strip():
        criteres.append('client : ' + a['q'].strip())
    pdf = export_pdf.historique(boutique_connectee(), commandes_list, _resume_historique(commandes_list), criteres)
    return Response(pdf, mimetype='application/pdf', headers={
        'Content-Disposition': f"attachment; filename=historique-{datetime.utcnow().strftime('%Y-%m-%d')}.pdf"})


@boutique_bp.route('/historique.csv')
@login_required
def historique_csv():
    sortie = io.StringIO()
    w = csv.writer(sortie, delimiter=';')
    w.writerow(['N°', 'Date commande', 'Provenance', 'Client', 'Téléphone', 'Adresse', 'Zone', 'Articles',
                'Sous-total (FCFA)', 'Frais livraison (FCFA)', 'Total (FCFA)', 'Statut', 'Livreur', 'Date livraison'])
    for c in _filtrer_historique(request.args):
        w.writerow([c.numero, c.date_commande.strftime('%d/%m/%Y %H:%M'), c.source_libelle, c.client_nom,
                    c.client_telephone, c.client_adresse, c.zone.nom if c.zone else '',
                    c.articles_texte,
                    f'{c.sous_total:.0f}', f'{c.frais_livraison or 0:.0f}', f'{c.total:.0f}', c.statut_libelle, (c.livre_par_nom if c.statut in ('livree', 'retournee') else (c.livreur.nom if c.livreur else '')),
                    c.date_livraison.strftime('%d/%m/%Y %H:%M') if c.date_livraison else ''])
    # BOM UTF-8 : Excel affiche alors correctement les accents
    return Response('\ufeff' + sortie.getvalue(), mimetype='text/csv; charset=utf-8',
                    headers={'Content-Disposition': 'attachment; filename=historique-commandes.csv'})

# ==================== RETOURS / ÉCHANGES ====================

def montant_rembourse(commande, lignes):
    """Prix des articles rendus, moins leur part de la réduction (code promo, fidélité)."""
    brut = sum(l['prix'] * l['quantite'] for l in lignes)
    if commande.remise and commande.sous_total:
        return round(brut * commande.net_articles / commande.sous_total)
    return brut


@boutique_bp.route('/commande/<int:commande_id>/retour', methods=['GET', 'POST'])
@login_required
def retour_commande(commande_id):
    commande = commande_de_la_boutique(commande_id)
    if not commande or commande.statut not in ('livree', 'retournee'):
        flash('Seule une commande livrée peut faire l\'objet d\'un retour', 'danger')
        return redirect(url_for('boutique.commande_details', commande_id=commande_id))

    restant = stock.quantites_retournables(commande)
    if request.method == 'POST':
        type_retour = 'echange' if request.form.get('type') == 'echange' else 'retour'
        lignes = []
        for i, ligne in enumerate(commande.articles_json):
            qte = min(max(request.form.get(f'qte_{i}', 0, type=int) or 0, 0), restant.get(i, 0))
            if qte:
                lignes.append({'index': i, 'nom': ligne['nom'], 'prix': ligne['prix'], 'quantite': qte,
                               'article_id': ligne.get('article_id'), 'options': ligne.get('options'),
                               'variante': ligne.get('variante')})
        if not lignes:
            flash('Indiquez au moins un article rapporté', 'danger')
            return redirect(url_for('boutique.retour_commande', commande_id=commande.id))

        motif = (request.form.get('motif') or '').strip() or None
        retour = Retour(commande=commande, type=type_retour, motif=motif, lignes=lignes,
                        montant=montant_rembourse(commande, lignes))
        db.session.add(retour)
        for l in lignes:  # les articles rapportés reviennent en stock
            stock.mouvement_ligne(l, commande.boutique_id, l['quantite'], 'retour', commande,
                                  f"{retour.type_libelle} - commande n°{commande.numero}" + (f" : {motif}" if motif else ''))
        if type_retour == 'retour':
            a_rendre = creances.appliquer_retour(commande, retour.montant)
            if a_rendre < retour.montant:
                flash(f'Vente à crédit : {msg.fcfa(retour.montant - a_rendre)} déduits de ce que le client devait'
                      + (f', {msg.fcfa(a_rendre)} à lui rendre.' if a_rendre else ' (rien à lui rendre).'), 'info')
            if a_rendre:
                caisse.ajouter(commande.boutique_id, 'remboursement', -a_rendre,
                               f'Remboursement retour commande n°{commande.numero} ({commande.client_nom})',
                               commande_id=commande.id)
            if not any(stock.quantites_retournables(commande).values()):
                commande.statut = 'retournee'
        db.session.commit()

        if type_retour == 'echange':
            flash('Retour enregistré et remis en stock. Saisissez maintenant les articles donnés en échange.', 'success')
            return redirect(url_for('boutique.nouvelle_commande', source=commande.source if commande.source != 'catalogue' else 'autre',
                                    client_nom=commande.client_nom, client_telephone=commande.client_telephone,
                                    client_adresse=commande.client_adresse, zone_id=commande.zone_id or '',
                                    instructions=f'Échange de la commande n°{commande.numero}'))
        flash(f'Retour enregistré : {msg.fcfa(retour.montant)} à rembourser au client. Articles remis en stock.', 'success')
        return redirect(url_for('boutique.commande_details', commande_id=commande.id))

    return render_template('boutique/retour.html', commande=commande, restant=restant, fcfa=msg.fcfa)

# ==================== INVENTAIRE / STOCK ====================

@boutique_bp.route('/inventaire', methods=['GET', 'POST'])
@login_required
def inventaire():
    articles_list = (Article.query.filter_by(boutique_id=current_user.id)
                     .order_by(Article.archive, Article.numero).all())
    # ?article=12 : on arrive de la fiche d'un article, la page s'ouvre sur lui
    choisi = next((a for a in articles_list if a.id == request.args.get('article', type=int)), None)
    if request.method == 'POST':
        changements = 0
        for article in articles_list:
            if article.suit_variantes:
                # Comptage variante par variante (cases laissées vides : inchangées)
                comptes = {}
                for cle, _ in article.combinaisons():
                    valeur = (request.form.get(f'compte_{article.id}::{cle}') or '').strip()
                    if valeur.isdigit() and int(valeur) != article.stock_variante(cle):
                        comptes[cle] = int(valeur)
                if comptes:
                    stock.regler_variantes(article, comptes, 'inventaire', 'Inventaire')
                    changements += 1
                continue
            valeur = (request.form.get(f'compte_{article.id}') or '').strip()
            if valeur == '' or not valeur.isdigit():
                continue
            compte = int(valeur)
            if article.stock is None:  # début du suivi pour cet article
                article.stock = 0
                stock.mouvement(article, compte, 'inventaire', note='Début du suivi (inventaire)')
                changements += 1
            elif compte != article.stock:
                stock.mouvement(article, compte - article.stock, 'inventaire',
                                note=f'Inventaire : compté {compte}, attendu {article.stock}')
                changements += 1
        db.session.commit()
        flash(f'Inventaire enregistré : {changements} article(s) corrigé(s).' if changements
              else 'Inventaire enregistré : aucun écart.', 'success')
        return redirect(url_for('boutique.inventaire', article=choisi.id if choisi else None))

    suivis = [a for a in articles_list if a.stock is not None]
    resume = {
        'suivis': len(suivis),
        'unites': sum(max(a.stock, 0) for a in suivis),
        'valeur': sum(sum(max(v['stock'], 0) * v['prix'] for v in a.lignes_variantes()) if a.suit_variantes
                      else max(a.stock, 0) * a.prix for a in suivis),
        'ruptures': sum(a.stock <= 0 for a in suivis),
        'faibles': sum(0 < a.stock <= 3 for a in suivis),
        'variantes_epuisees': sum(a.variantes_epuisees for a in suivis if not a.archive and a.stock > 0),
    }
    return render_template('boutique/inventaire.html', articles=articles_list, choisi=choisi, resume=resume, fcfa=msg.fcfa)

@boutique_bp.route('/inventaire/entree', methods=['POST'])
@login_required
def entree_stock():
    # « 12 » = l'article n°id 12 ; « 12::Couleur=Noir|Pointure=26 » = une de ses variantes
    article_id, _, cle = (request.form.get('article_id') or '').partition('::')
    article = Article.query.filter_by(id=int(article_id) if article_id.isdigit() else 0,
                                      boutique_id=current_user.id).first_or_404()
    quantite = request.form.get('quantite', type=int) or 0
    if article.suit_variantes and cle not in dict(article.combinaisons()):
        flash(f'« {article.nom} » : choisissez la variante reçue (pointure, couleur…).', 'danger')
    elif quantite <= 0:
        flash('Quantité invalide', 'danger')
    else:
        if article.stock is None:
            article.stock = 0
        stock.mouvement(article, quantite, 'entree', note=(request.form.get('note') or 'Réception de marchandise'),
                        variante=cle or None)
        db.session.commit()
        detail = f' ({article.libelle_cle(cle)} : {article.stock_variante(cle)})' if cle else ''
        flash(f'+{quantite} « {article.nom} »{detail} : stock total {article.stock}', 'success')
    return redirect(url_for('boutique.inventaire'))

@boutique_bp.route('/inventaire/mouvements')
@login_required
def mouvements_stock():
    requete = MouvementStock.query.filter_by(boutique_id=current_user.id)
    article_id = request.args.get('article', type=int)
    if article_id:
        requete = requete.filter_by(article_id=article_id)
    return render_template('boutique/mouvements.html',
                           mouvements=requete.order_by(MouvementStock.date.desc()).limit(500).all(),
                           articles=Article.query.filter_by(boutique_id=current_user.id).order_by(Article.nom).all(),
                           article_id=article_id)


@boutique_bp.route('/zones/modele', methods=['GET', 'POST'])
@login_required
def zones_modele():
    """Démarrage rapide : zones types de Lomé, à ajuster avant création."""
    existantes = {z.nom.strip().lower() for z in current_user.zones}
    if request.method == 'POST':
        creees = 0
        for i in request.form.getlist('choisie'):
            nom = (request.form.get(f'nom_{i}') or '').strip()
            if not nom or nom.lower() in existantes:
                continue
            livreur = Livreur.query.filter_by(id=request.form.get(f'livreur_{i}', type=int),
                                              boutique_id=current_user.id).first()
            db.session.add(Zone(boutique_id=current_user.id, nom=nom[:100],
                                quartiers=(request.form.get(f'quartiers_{i}') or '').strip() or None,
                                frais=lire_prix(request.form.get(f'frais_{i}')) or 0, livreur=livreur))
            existantes.add(nom.lower())
            creees += 1
        db.session.commit()
        flash(f'{creees} zone(s) créée(s). Vos clients verront le prix de livraison en choisissant leur zone.', 'success')
        return redirect(url_for('boutique.livreurs') + '#zones')

    livreurs_actifs = Livreur.query.filter_by(boutique_id=current_user.id, actif=True).order_by(Livreur.nom).all()
    return render_template('boutique/zones_modele.html', modele=ZONES_LOME, existantes=existantes,
                           livreurs=livreurs_actifs)

# ==================== COMPTE ====================

@boutique_bp.app_context_processor
def injecter_compteurs():
    """Pastille « nouvelles commandes » dans la barre du haut."""
    if current_user.is_authenticated and hasattr(current_user, 'nom_boutique') and request.blueprint == 'boutique':
        return {'nouvelles_commandes': Commande.query.filter_by(boutique_id=current_user.id, statut='nouvelle').count(),
                'messages_non_lus': discussions.non_lus_boutique(current_user.id) + discussions.non_lus_equipe(current_user.id, moi_equipe()),
                'demandes_a_traiter': demandes.nombre_a_traiter(current_user.id),
                'paiements_a_valider': (len(creances.en_attente(current_user.id)) + len(demandes_gerant.en_attente(current_user.id)))
                                       if peut('boutique.valider_paiement_creance') else 0}
    return {'nouvelles_commandes': 0, 'messages_non_lus': 0, 'demandes_a_traiter': 0, 'paiements_a_valider': 0}

@boutique_bp.route('/mot_de_passe', methods=['GET', 'POST'])
@login_required
def changer_mot_de_passe():
    if request.method == 'POST':
        actuel = request.form.get('actuel') or ''
        nouveau = request.form.get('nouveau') or ''
        if not current_user.verifier_mot_de_passe(actuel):
            flash('Mot de passe actuel incorrect', 'danger')
        elif nouveau != request.form.get('confirmation'):
            flash('Les deux nouveaux mots de passe ne correspondent pas', 'danger')
        elif not MDP_FORT.match(nouveau):
            flash(MSG_MDP_FAIBLE, 'danger')
        elif nouveau == actuel:
            flash('Le nouveau mot de passe doit être différent de l\'actuel', 'warning')
        else:
            current_user.set_mot_de_passe(nouveau)
            db.session.commit()
            flash('Mot de passe changé. Utilisez-le à votre prochaine connexion.', 'success')
            return redirect(url_for('boutique.dashboard'))
        return redirect(url_for('boutique.changer_mot_de_passe'))
    return render_template('boutique/mot_de_passe.html')

@boutique_bp.route('/livreurs/<int:livreur_id>/espace')
@login_required
def envoyer_espace_livreur(livreur_id):
    """Ouvre WhatsApp avec le lien de l'espace personnel du livreur."""
    livreur = Livreur.query.filter_by(id=livreur_id, boutique_id=current_user.id).first_or_404()
    if not livreur.code_acces:
        livreur.code_acces = nouveau_code_lien()
        db.session.commit()
    lien = url_for('client.espace_livreur', code=livreur.code_acces, _external=True)
    return redirect(msg.lien_whatsapp(livreur.telephone, msg.espace_livreur(livreur, lien)))

@boutique_bp.route('/livreurs/<int:livreur_id>/nouveau_lien', methods=['POST'])
@login_required
def nouveau_lien_livreur(livreur_id):
    livreur = Livreur.query.filter_by(id=livreur_id, boutique_id=current_user.id).first_or_404()
    livreur.code_acces = nouveau_code_lien()
    db.session.commit()
    flash(f"Nouveau lien créé pour {livreur.nom} : l'ancien ne marche plus. Renvoyez-lui son espace.", 'success')
    return redirect(url_for('boutique.livreurs'))

# ==================== CAISSE ====================

def _livrees_non_reglees():
    return (Commande.query.filter(Commande.boutique_id == current_user.id, Commande.statut.in_(['livree', 'retournee']),
                                  Commande.livreur_id.isnot(None), Commande.reglee.is_(False))
            .order_by(Commande.date_livraison).all())


def _frais_a_payer():
    return (Commande.query.filter(Commande.boutique_id == current_user.id, Commande.statut.in_(['livree', 'retournee']),
                                  Commande.livreur_id.isnot(None), Commande.frais_payes.is_(False),
                                  Commande.frais_livraison > 0)
            .order_by(Commande.date_livraison).all())


def _journal_caisse(args):
    """(solde, mouvements, du, au, entrées, sorties) de la période demandée (par défaut : le mois en cours)."""
    solde = db.session.query(db.func.coalesce(db.func.sum(MouvementCaisse.montant), 0)).filter(
        MouvementCaisse.boutique_id == current_user.id).scalar()

    aujourd_hui = datetime.utcnow()
    du, fin = _bornes(args.get('du'), args.get('au'))
    du = du or aujourd_hui.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    fin = fin or aujourd_hui.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    au = fin - timedelta(minutes=1)
    journal = (MouvementCaisse.query.filter_by(boutique_id=current_user.id)
               .filter(MouvementCaisse.date >= du, MouvementCaisse.date < fin)
               .order_by(MouvementCaisse.date.desc()).all())
    entrees = sum(m.montant for m in journal if m.montant > 0)
    sorties = -sum(m.montant for m in journal if m.montant < 0)
    return solde, journal, du, au, entrees, sorties


@boutique_bp.route('/caisse.pdf')
@login_required
def caisse_pdf():
    import export_pdf   # chargé seulement quand on télécharge
    solde, journal, du, au, entrees, sorties = _journal_caisse(request.args)
    f = '%d/%m/%Y %H:%M'
    pdf = export_pdf.journal_caisse(boutique_connectee(), journal, caisse.articles_des_mouvements(current_user.id, journal),
                                    f'du {du.strftime(f)} au {au.strftime(f)}', entrees, sorties, solde)
    return Response(pdf, mimetype='application/pdf', headers={
        'Content-Disposition': f"attachment; filename=caisse-{du.strftime('%Y-%m-%d')}-au-{au.strftime('%Y-%m-%d')}.pdf"})


@boutique_bp.route('/caisse')
@login_required
def page_caisse():
    solde, journal, du, au, entrees, sorties = _journal_caisse(request.args)
    aujourd_hui = datetime.utcnow()
    charges_par_categorie = {}
    for m in journal:
        if m.type == 'charge':
            charges_par_categorie[m.categorie or 'Divers'] = charges_par_categorie.get(m.categorie or 'Divers', 0) - m.montant

    # Argent encore chez les livreurs, et frais à leur payer
    a_recuperer = {}
    for c in _livrees_non_reglees():
        a_recuperer.setdefault(c.livreur, []).append(c)
    frais_dus = {}
    for c in _frais_a_payer():
        frais_dus.setdefault(c.livreur, []).append(c)

    return render_template('boutique/caisse.html', modes_abonnement=abonnement.MODES, solde=solde, journal=journal,
                           articles=caisse.articles_des_mouvements(current_user.id, journal), entrees=entrees, sorties=sorties,
                           charges_par_categorie=sorted(charges_par_categorie.items(), key=lambda x: -x[1]),
                           a_recuperer=a_recuperer, frais_dus=frais_dus, a_remettre=caisse.a_remettre,
                           du=du.strftime('%Y-%m-%dT%H:%M'), au=au.strftime('%Y-%m-%dT%H:%M'),
                           categories=MouvementCaisse.CATEGORIES, types=MouvementCaisse.TYPES,
                           aujourdhui=aujourd_hui.strftime('%Y-%m-%d'), fcfa=msg.fcfa)


@boutique_bp.route('/caisse/versement/<int:livreur_id>', methods=['POST'])
@login_required
def caisse_versement(livreur_id):
    livreur = Livreur.query.filter_by(id=livreur_id, boutique_id=current_user.id).first_or_404()
    ids = {int(i) for i in request.form.getlist('commande_id') if i.isdigit()}
    commandes_sel = [c for c in _livrees_non_reglees() if c.livreur_id == livreur.id and c.id in ids]
    montant = caisse.enregistrer_versement(livreur, commandes_sel)
    db.session.commit()
    if montant:
        flash(f'Versement de {livreur.nom} enregistré : {msg.fcfa(montant)} entrés en caisse.', 'success')
    else:
        flash('Cochez au moins une commande', 'warning')
    return redirect(url_for('boutique.page_caisse'))


@boutique_bp.route('/caisse/paiement_livreur/<int:livreur_id>', methods=['POST'])
@login_required
def caisse_paiement_livreur(livreur_id):
    livreur = Livreur.query.filter_by(id=livreur_id, boutique_id=current_user.id).first_or_404()
    commandes_sel = [c for c in _frais_a_payer() if c.livreur_id == livreur.id]
    montant = caisse.payer_livreur(livreur, commandes_sel)
    db.session.commit()
    if montant:
        flash(f'{msg.fcfa(montant)} de frais de livraison payés à {livreur.nom}.', 'success')
    return redirect(url_for('boutique.page_caisse'))


@boutique_bp.route('/caisse/mouvement', methods=['POST'])
@login_required
def caisse_mouvement():
    """Charge, apport ou retrait saisi à la main."""
    type_mouvement = request.form.get('type')
    montant = lire_prix(request.form.get('montant'))
    if type_mouvement not in ('charge', 'apport', 'retrait') or not montant:
        flash('Indiquez un montant valide', 'danger')
        return redirect(url_for('boutique.page_caisse'))
    categorie = request.form.get('categorie') if type_mouvement == 'charge' else None
    if categorie == abonnement.CATEGORIE:
        flash("L'abonnement logiciel s'enregistre avec le moyen de paiement et la référence du dépôt.", 'warning')
        return redirect(url_for('boutique.abonnement_page'))
    if categorie and categorie not in MouvementCaisse.CATEGORIES:
        categorie = 'Divers'
    libelle = (request.form.get('libelle') or '').strip() or (categorie or MouvementCaisse.TYPES[type_mouvement][0])
    date = _lire_date(request.form.get('date'))
    if date:  # garde l'heure actuelle pour la date choisie
        maintenant = datetime.utcnow()
        date = date.replace(hour=maintenant.hour, minute=maintenant.minute)
    caisse.ajouter(current_user.id, type_mouvement, montant if type_mouvement == 'apport' else -montant,
                   libelle, categorie=categorie, date=date)
    db.session.commit()
    flash(f'{MouvementCaisse.TYPES[type_mouvement][0]} enregistré(e) : {msg.fcfa(montant)}', 'success')
    return redirect(url_for('boutique.page_caisse'))


@boutique_bp.route('/caisse/mouvement/<int:mouvement_id>/supprimer', methods=['POST'])
@login_required
def caisse_supprimer(mouvement_id):
    """Corriger une erreur de saisie (charges, apports, retraits uniquement)."""
    m = MouvementCaisse.query.filter_by(id=mouvement_id, boutique_id=current_user.id).first_or_404()
    if m.categorie == abonnement.CATEGORIE:
        flash("Un paiement d'abonnement ne peut pas être supprimé ici. Contactez LivraPlus en cas d'erreur.", 'warning')
    elif m.type in ('charge', 'apport', 'retrait'):
        db.session.delete(m)
        db.session.commit()
        flash('Mouvement supprimé', 'warning')
    return redirect(url_for('boutique.page_caisse'))

# ==================== SUIVI GPS DES LIVREURS ====================

@boutique_bp.route('/api/livreurs-en-route')
@login_required
def api_livreurs_en_route():
    """Carte « En cours » : position de chaque livreur et ses commandes en route."""
    en_cours = Commande.query.filter_by(boutique_id=current_user.id, statut='en_livraison').all()
    livreurs = {}
    for c in en_cours:
        if not c.livreur:
            continue
        l = livreurs.setdefault(c.livreur_id, {
            'nom': c.livreur.nom, 'telephone': c.livreur.telephone, 'commandes': [],
            'lat': c.livreur.position_lat, 'lng': c.livreur.position_lng,
            'heure': c.livreur.position_at.strftime('%H:%M') if c.livreur.position_at else None,
            'il_y_a_s': int((datetime.utcnow() - c.livreur.position_at).total_seconds()) if c.livreur.position_at else None})
        s = suivi_gps.situation(c)
        l['commandes'].append({'numero': c.numero, 'client': c.client_nom, 'adresse': c.client_adresse,
                               'lat': c.latitude, 'lng': c.longitude,
                               'distance_km': s['distance_km'] if s else None, 'arrivee_min': s['arrivee_min'] if s else None,
                               'lien': url_for('boutique.commande_details', commande_id=c.id)})
    return jsonify(livreurs=list(livreurs.values()))


@boutique_bp.route('/api/commande/<int:commande_id>/trajet')
@login_required
def api_trajet_commande(commande_id):
    commande = Commande.query.filter_by(id=commande_id, boutique_id=current_user.id).first_or_404()
    return jsonify(points=suivi_gps.trajet(commande),
                   destination={'lat': commande.latitude, 'lng': commande.longitude} if commande.latitude is not None else None,
                   situation=suivi_gps.situation(commande))

# ==================== DISCUSSIONS ====================

def moi_equipe():
    """Qui je suis dans les discussions d'équipe : 'gerant' ou 'vendeur:<id>'."""
    return f'vendeur:{current_user.vendeur.id}' if getattr(current_user, 'est_vendeur', False) else 'gerant'


def _discussion_de_la_boutique(discussion_id):
    from models import Discussion
    d = Discussion.query.filter_by(id=discussion_id, boutique_id=current_user.id).first_or_404()
    if d.equipe and not discussions.voit_equipe(d, moi_equipe()):
        abort(404)                      # discussion privée d'un autre vendeur
    return d


def _titre_equipe(d):
    if d.equipe == 'tous':
        return "👥 Toute l'équipe", 'Le gérant et tous les vendeurs (les livreurs et les clients ne voient pas)'
    if moi_equipe() == 'gerant':
        from models import Vendeur
        v = db.session.get(Vendeur, d.vendeur_id)
        return f'🔒 {v.prenom} {v.nom} (privé)' if v else '🔒 Vendeur', 'Seuls vous et ce vendeur voyez cette discussion'
    return '🔒 Le gérant (privé)', 'Seuls vous et le gérant voyez cette discussion'


@boutique_bp.route('/discussions')
@login_required
def discussions_liste():
    """Toutes les discussions : générale (livreurs) + une par commande, les plus récentes d'abord."""
    from models import Discussion
    generale = discussions.discussion_generale(current_user.id)
    privees = [discussions.discussion_privee(l) for l in
               Livreur.query.filter_by(boutique_id=current_user.id, actif=True).order_by(Livreur.nom).all()]
    privees.sort(key=lambda d: d.dernier_message_at or datetime.min, reverse=True)
    fils = (Discussion.query.filter(Discussion.boutique_id == current_user.id, Discussion.commande_id.isnot(None),
                                    Discussion.dernier_message_at.isnot(None))
            .order_by(Discussion.dernier_message_at.desc()).limit(100).all())
    lignes = []
    for d in [generale] + privees + fils:
        dernier = discussions.dernier_message(d)
        lignes.append({'d': d, 'dernier': dernier, 'apercu': discussions.apercu(dernier) if dernier else '',
                       'non_lus': discussions.non_lus(d, 'boutique')})
    moi = moi_equipe()
    equipe = []
    for d in discussions.discussions_equipe(current_user.id, moi):
        dernier = discussions.dernier_message(d)
        equipe.append({'d': d, 'titre': _titre_equipe(d)[0], 'dernier': dernier,
                       'apercu': discussions.apercu(dernier) if dernier else '', 'non_lus': discussions.non_lus(d, moi)})
    return render_template('boutique/discussions.html', lignes=lignes, equipe=equipe)


@boutique_bp.route('/discussions/<int:discussion_id>')
@login_required
def discussion(discussion_id):
    d = _discussion_de_la_boutique(discussion_id)
    c = d.commande
    if c:
        titre = f'Commande n°{c.numero} · {c.client_nom}'
        sous_titre = 'Vous, le client' + (f' et le livreur {c.livreur.nom}' if c.livreur else ' (pas encore de livreur)')
        secours = msg.lien_whatsapp(c.client_telephone, f"Bonjour {c.client_nom}, nous vous avons écrit au sujet de votre commande n°{c.numero} : "
                                    + url_for('client.discussion_client', code=c.code_suivi, _external=True))
    elif d.equipe:
        titre, sous_titre = _titre_equipe(d)
        secours = None
    elif d.est_privee:
        titre = f'🔒 {d.livreur.nom} (privé)'
        sous_titre, secours = 'Seuls vous et ce livreur voyez cette discussion', msg.lien_whatsapp(d.livreur.telephone, 'Bonjour, je vous ai écrit dans LivraPlus.')
    else:
        titre, sous_titre, secours = 'Discussion avec tous mes livreurs', 'Tous les livreurs voient ces messages', None
    return render_template('discussion.html', titre=titre, sous_titre=sous_titre, secours_wa=secours,
                           retour=url_for('boutique.commande_details', commande_id=c.id) if c else url_for('boutique.discussions_liste'),
                           url_messages=url_for('boutique.api_discussion_messages', discussion_id=d.id),
                           url_envoyer=url_for('boutique.api_discussion_messages', discussion_id=d.id),
                           rapides=discussions.MESSAGES_RAPIDES['boutique'] if c else
                           (['Bonjour 👋', "J'arrive à la boutique", 'Le stock de … est presque fini', 'Bien reçu ✅']
                            if d.equipe else ['Bonjour à tous 👋', 'Pensez à faire vos versements', 'Nouvelles courses disponibles']))


@boutique_bp.route('/livreur/<int:livreur_id>/discussion')
@login_required
def discussion_livreur_prive(livreur_id):
    livreur = Livreur.query.filter_by(id=livreur_id, boutique_id=current_user.id).first_or_404()
    return redirect(url_for('boutique.discussion', discussion_id=discussions.discussion_privee(livreur).id))


@boutique_bp.route('/commande/<int:commande_id>/discussion')
@login_required
def discussion_commande_boutique(commande_id):
    commande = Commande.query.filter_by(id=commande_id, boutique_id=current_user.id).first_or_404()
    return redirect(url_for('boutique.discussion', discussion_id=discussions.discussion_commande(commande).id))


@boutique_bp.route('/api/discussions/<int:discussion_id>/messages', methods=['GET', 'POST'])
@login_required
def api_discussion_messages(discussion_id):
    d = _discussion_de_la_boutique(discussion_id)
    qui_ = moi_equipe() if d.equipe else 'boutique'
    return _api_discussion(d, qui_, getattr(current_user, 'nom_utilisateur', None) or current_user.nom_boutique)


def _api_discussion(d, qui, nom):
    """Lecture (GET ?apres=<id>) et envoi (POST) des messages, pour tous les participants."""
    if request.method == 'POST':
        message, erreur = discussions.poster(d, qui, nom, request.form, request.files)
        if erreur:
            return jsonify(ok=False, erreur=erreur), 400
        return jsonify(ok=True, message=discussions.en_dict(message, qui, discussions.lectures(d)))
    liste = discussions.messages(d, qui, request.args.get('apres', 0, type=int))
    discussions.marquer_lu(d, qui)
    autres = [n for q, n in discussions.lectures(d).items() if q != qui]
    return jsonify(messages=liste, lu_jusqu_a=max(autres) if autres else 0)


@boutique_bp.route('/api/discussions/non-lus')
@login_required
def api_discussions_non_lus():
    return jsonify(non_lus=discussions.non_lus_boutique(current_user.id) + discussions.non_lus_equipe(current_user.id, moi_equipe()))

# ==================== MESSAGE POUR LE STATUT WHATSAPP ====================

@boutique_bp.route('/message-statut', methods=['POST'])
@login_required
def message_statut():
    """Enregistre le message du statut WhatsApp (vide ou « proposé » = message proposé par LivraPlus)."""
    boutique = boutique_connectee()
    texte = (request.form.get('texte') or '').strip()[:1500]
    boutique.message_statut = None if request.form.get('reinitialiser') or not texte else texte
    db.session.commit()
    flash('Message du statut enregistré' if boutique.message_statut else 'Message proposé rétabli', 'success')
    return redirect(url_for('boutique.partager') + '#statut')

# ==================== ABONNEMENT LIVRAPLUS ====================

@boutique_bp.route('/abonnement')
@login_required
def abonnement_page():
    boutique = boutique_connectee()
    gestionnaire = db.session.get(Boutique, abonnement.GESTIONNAIRE_ID)
    return render_template('boutique/abonnement.html', boutique=boutique, situation=abonnement.etat(boutique),
                           modes=abonnement.MODES, paiements=boutique.paiements_abonnement, fcfa=msg.fcfa,
                           aujourdhui=datetime.utcnow().strftime('%Y-%m-%d'), formules=abonnement.formules(toutes=False),
                           formule=abonnement.infos_formule(boutique), utilise=abonnement.utilisation(boutique),
                           gestionnaire=gestionnaire if gestionnaire and gestionnaire.id != boutique.id else None,
                           est_gestionnaire=abonnement.est_gestionnaire(boutique))


# ==================== GESTION DES ABONNEMENTS (boutique gestionnaire : L'UNIK) ====================

def _boutique_geree(boutique_id):
    b = db.session.get(Boutique, boutique_id)
    if not b or abonnement.est_gestionnaire(b):
        abort(404)
    return b


@boutique_bp.route('/abonnements')
@gestion_requise
def gestion_abonnements():
    """Toutes les boutiques : formule, situation, activation, paiements."""
    fiches = []
    toutes_formules = abonnement.formules()
    for b in Boutique.query.filter(Boutique.id != abonnement.GESTIONNAIRE_ID).order_by(Boutique.active, Boutique.date_inscription.desc()).all():
        activites = [d for d in [b.derniere_activite] + [v.derniere_activite for v in b.vendeurs] if d]
        fiches.append({'b': b, 'etat': abonnement.etat(b), 'formule': abonnement.infos_formule(b), 'modules': modules_boutique.actifs(b),
                       'utilise': abonnement.utilisation(b), 'derniere_activite': max(activites) if activites else None})
    mois = abonnement.cle_mois(datetime.utcnow().date())
    paiements = (PaiementAbonnement.query.filter(PaiementAbonnement.boutique_id != abonnement.GESTIONNAIRE_ID)
                 .order_by(PaiementAbonnement.created_at.desc()).limit(60).all())
    payantes = [f for f in fiches if f['etat']['exige']]
    resume = {
        'total': len(fiches), 'actives': sum(1 for f in fiches if f['b'].active),
        'attente_activation': sum(1 for f in fiches if not f['b'].active),
        'par_formule': {c: sum(1 for f in fiches if f['formule'] and f['formule']['code'] == c) for c in toutes_formules},
        'a_jour': sum(1 for f in payantes if f['etat']['niveau'] == 'ok'),
        'en_retard': sum(1 for f in fiches if f['etat']['bloque'] or f['etat']['niveau'] in ('jaune', 'orange', 'rouge')),
        'attendu': sum(f['etat']['prix'] for f in payantes),
        'encaisse_mois': sum(p.montant for p in paiements if p.statut == 'valide' and p.mois == mois),
    }
    filtre = request.args.get('voir') or ''
    if filtre == 'attente':
        fiches = [f for f in fiches if not f['b'].active]
    elif filtre == 'retard':
        fiches = [f for f in fiches if f['etat']['bloque'] or f['etat']['niveau'] in ('jaune', 'orange', 'rouge')]
    elif filtre in toutes_formules:
        fiches = [f for f in fiches if f['formule'] and f['formule']['code'] == filtre]
    resume['a_verifier'] = sum(1 for p in paiements if p.statut == 'valide' and not p.verifie)
    return render_template('boutique/gestion_abonnements.html', fiches=fiches, resume=resume, paiements=paiements,
                           comptes=abonnement.comptes(), modules=modules_boutique.MODULES,
                           formules=toutes_formules, fcfa=msg.fcfa, modes=PaiementAbonnement.MODES, filtre=filtre,
                           couleurs=abonnement.COULEURS, icones=abonnement.ICONES,
                           mois_libelle=abonnement.libelle_mois(mois), premier_mois=abonnement.premier_mois_par_defaut(),
                           aujourdhui=datetime.utcnow().date())


@boutique_bp.route('/abonnements/<int:boutique_id>/formule', methods=['POST'])
@gestion_requise
def gestion_formule(boutique_id):
    """Programmer l'abonnement : formule, prix (remise possible), premier mois facturé, fin de l'essai."""
    b = _boutique_geree(boutique_id)
    code = request.form.get('formule') or ''
    toutes_formules = abonnement.formules()
    if code and code not in toutes_formules:
        flash('Formule inconnue', 'danger')
        return redirect(url_for('boutique.gestion_abonnements'))
    prix = None
    if code and not toutes_formules[code]['essai_jours'] and (request.form.get('prix') or '').strip():
        prix = lire_prix(request.form.get('prix'))
        if prix is None or prix < 0:
            flash('Prix invalide', 'danger')
            return redirect(url_for('boutique.gestion_abonnements'))
    debut = (request.form.get('debut') or '').strip() or None
    if debut and not re.fullmatch(r'20\d\d-(0[1-9]|1[0-2])', debut):
        flash('Mois de début invalide', 'danger')
        return redirect(url_for('boutique.gestion_abonnements'))
    essai_fin = _lire_date(request.form.get('essai_fin'))
    abonnement.choisir_formule(b, code, prix=prix, debut=debut, essai_fin=essai_fin.date() if essai_fin else None)
    if not code:
        flash(f"{b.nom_boutique} : aucune formule (rien à payer, aucune limite)", 'success')
    elif b.essai_fin:
        flash(f"{b.nom_boutique} : formule {toutes_formules[code]['nom']}, essai gratuit jusqu'au {b.essai_fin.strftime('%d/%m/%Y')}", 'success')
    elif b.abonnement_prix:
        flash(f"{b.nom_boutique} : formule {toutes_formules[code]['nom']}, {msg.fcfa(b.abonnement_prix or 0)} par mois "
              f"à partir de {abonnement.libelle_mois(b.abonnement_debut)}", 'success')
    else:
        flash(f"{b.nom_boutique} : formule {toutes_formules[code]['nom']} (gratuite)", 'success')
    return redirect(url_for('boutique.gestion_abonnements', _anchor=f'b{b.id}'))


@boutique_bp.route('/abonnements/<int:boutique_id>/modules', methods=['POST'])
@gestion_requise
def gestion_modules(boutique_id):
    """Choisir les modules de la boutique (ex. Mixx & Flooz seulement)."""
    b = _boutique_geree(boutique_id)
    codes = [c for c in request.form.getlist('modules') if c in modules_boutique.MODULES]
    if not codes:
        flash('Gardez au moins un module actif (sinon désactivez plutôt la boutique).', 'danger')
        return redirect(url_for('boutique.gestion_abonnements', _anchor=f'b{b.id}'))
    modules_boutique.regler(b, codes)
    flash(f"{b.nom_boutique} : modules actifs → " + ', '.join(modules_boutique.MODULES[c][0] for c in codes), 'success')
    return redirect(url_for('boutique.gestion_abonnements', _anchor=f'b{b.id}'))


@boutique_bp.route('/abonnements/<int:boutique_id>/activer', methods=['POST'])
@gestion_requise
def gestion_activer(boutique_id):
    """Activer (nouvelle inscription) ou désactiver une boutique."""
    b = _boutique_geree(boutique_id)
    b.active = request.form.get('active') == '1'
    essai = next((c for c, f in abonnement.formules(toutes=False).items() if f['essai_jours']), None)
    if b.active and not b.formule and request.form.get('essai') and essai:
        abonnement.choisir_formule(b, essai)
    db.session.commit()
    flash(f"{b.nom_boutique} " + ('activée' + (f" (essai Démarrage jusqu'au {b.essai_fin.strftime('%d/%m/%Y')})" if b.essai_fin else '')
                                  if b.active else 'désactivée : elle ne peut plus se connecter'), 'success' if b.active else 'warning')
    return redirect(url_for('boutique.gestion_abonnements', _anchor=f'b{b.id}'))


@boutique_bp.route('/abonnements/<int:boutique_id>/encaisser', methods=['POST'])
@gestion_requise
def gestion_encaisser(boutique_id):
    """Enregistrer un paiement reçu pour le mois dû de cette boutique."""
    b = _boutique_geree(boutique_id)
    date_depot = _lire_date(request.form.get('date_paiement'))
    preuve, erreur = abonnement.lire_preuve(request.files.get('preuve'))
    if not erreur:
        paiement, erreur = abonnement.enregistrer(b, request.form.get('mode') or 'especes', request.form.get('reference'),
                                                  date_depot.date() if date_depot else datetime.utcnow().date(),
                                                  par=_gestionnaire_nom() + " (gestion des abonnements)", verifie=True, preuve=preuve)
    if erreur:
        flash(f'{b.nom_boutique} : {erreur}', 'danger')
        return redirect(url_for('boutique.gestion_abonnements', _anchor=f'b{b.id}'))
    flash(f'{b.nom_boutique} : {paiement.mois_libelle} payé ({msg.fcfa(paiement.montant)}). Envoyez-lui le reçu.', 'success')
    return redirect(url_for('boutique.recu_abonnement', paiement_id=paiement.id, nouveau=1))


def _gestionnaire_nom():
    if current_user.is_authenticated and abonnement.est_gestionnaire(boutique_connectee()):
        return boutique_connectee().nom_boutique
    return 'Administrateur LivraPlus'


@boutique_bp.route('/abonnements/paiement/<int:paiement_id>/verifier', methods=['POST'])
@gestion_requise
def gestion_verifier_paiement(paiement_id):
    """Paiement déclaré par une boutique : l'argent est bien reçu."""
    p = db.session.get(PaiementAbonnement, paiement_id)
    if not p or abonnement.est_gestionnaire(p.boutique) or p.statut != 'valide':
        abort(404)
    p.verifie, p.verifie_le = True, datetime.utcnow()
    db.session.commit()
    flash(f'Paiement de {p.boutique.nom_boutique} ({p.mois_libelle}) confirmé. Vous pouvez lui renvoyer le reçu.', 'success')
    return redirect(url_for('boutique.recu_abonnement', paiement_id=p.id))


@boutique_bp.route('/abonnements/formules', methods=['POST'])
@gestion_requise
def gestion_formules_creer():
    """Nouvelle formule (ex. « Premium Pro Max » à 50 000 FCFA)."""
    f, _, erreur = abonnement.enregistrer_formule(None, _donnees_formule())
    flash(erreur or f"Formule « {f.nom} » créée ({msg.fcfa(f.prix) + ' par mois' if f.prix else 'gratuite'})",
          'danger' if erreur else 'success')
    return redirect(url_for('boutique.gestion_abonnements', formules=1, _anchor='formules'))


@boutique_bp.route('/abonnements/formules/<int:formule_id>', methods=['POST'])
@gestion_requise
def gestion_formules_modifier(formule_id):
    """Modifier le prix, le nom, les limites… d'une formule."""
    from models import Formule
    f = db.session.get(Formule, formule_id) or abort(404)
    f, suivies, erreur = abonnement.enregistrer_formule(f, _donnees_formule(), bool(request.form.get('appliquer')))
    if erreur:
        flash(erreur, 'danger')
    else:
        flash(f"Formule « {f.nom} » enregistrée" + (f" : nouveau prix appliqué à {suivies} boutique(s)" if suivies else ''), 'success')
    return redirect(url_for('boutique.gestion_abonnements', formules=1, _anchor='formules'))


@boutique_bp.route('/abonnements/formules/<int:formule_id>/supprimer', methods=['POST'])
@gestion_requise
def gestion_formules_supprimer(formule_id):
    """Supprimer une formule que plus aucune boutique n'utilise (sinon : la masquer)."""
    from models import Formule
    f = db.session.get(Formule, formule_id) or abort(404)
    if f.code == abonnement.FORMULE_PHARE or abonnement.nb_boutiques(f.code):
        flash(f"« {f.nom} » est utilisée par des boutiques : changez d'abord leur formule, ou décochez « Proposée aux boutiques ».", 'warning')
    else:
        db.session.delete(f)
        db.session.commit()
        flash(f"Formule « {f.nom} » supprimée", 'success')
    return redirect(url_for('boutique.gestion_abonnements', formules=1, _anchor='formules'))


def _donnees_formule():
    fo = request.form
    return {'nom': fo.get('nom'), 'prix': fo.get('prix'), 'articles': fo.get('articles'), 'videos': fo.get('videos'),
            'module': fo.get('module'), 'essai_jours': fo.get('essai_jours'), 'couleur': fo.get('couleur'),
            'icone': fo.get('icone'), 'visible': fo.get('visible')}


@boutique_bp.route('/abonnements/paiement/<int:paiement_id>/annuler', methods=['POST'])
@gestion_requise
def gestion_annuler_paiement(paiement_id):
    """Référence fausse ou dépôt non reçu : le mois redevient dû."""
    p = db.session.get(PaiementAbonnement, paiement_id)
    if not p or abonnement.est_gestionnaire(p.boutique):
        abort(404)
    abonnement.annuler(p)
    flash(f'Paiement de {p.boutique.nom_boutique} ({p.mois_libelle}) annulé', 'warning')
    return redirect(url_for('boutique.gestion_abonnements'))


@boutique_bp.route('/abonnement/payer', methods=['POST'])
@login_required
def abonnement_payer():
    boutique = boutique_connectee()
    date_depot = _lire_date(request.form.get('date_paiement'))
    preuve, erreur = abonnement.lire_preuve(request.files.get('preuve'))
    if not erreur:
        paiement, erreur = abonnement.enregistrer(boutique, request.form.get('mode'), request.form.get('reference'),
                                                  date_depot.date() if date_depot else None,
                                                  par=getattr(current_user, 'nom_utilisateur', None), preuve=preuve)
    if erreur:
        flash(erreur, 'danger')
    else:
        flash(f"Merci ! Abonnement de {paiement.mois_libelle} enregistré ({msg.fcfa(paiement.montant)}, "
              f"{paiement.mode_libelle}). Votre espace est actif. Envoyez maintenant le reçu sur WhatsApp.", 'success')
        if not abonnement.est_gestionnaire(boutique):
            try:   # la boutique gestionnaire est prévenue sur son téléphone : paiement à vérifier
                notifications.envoyer_boutique(abonnement.GESTIONNAIRE_ID, '💰 Abonnement payé',
                                               f"{boutique.nom_boutique} : {paiement.mois_libelle}, {msg.fcfa(paiement.montant)} "
                                               f"({paiement.mode_libelle}). À vérifier.",
                                               url_for('boutique.recu_abonnement', paiement_id=paiement.id), tag=f'abo-{paiement.id}')
            except Exception:
                pass
        return redirect(url_for('boutique.recu_abonnement', paiement_id=paiement.id, nouveau=1))
    return redirect(url_for('boutique.page_caisse') if request.form.get('retour') == 'caisse'
                    else url_for('boutique.abonnement_page'))


def _paiement_visible(paiement_id):
    """Le paiement, s'il est visible par l'utilisateur : la boutique qui a payé, ou la gestion des abonnements."""
    p = db.session.get(PaiementAbonnement, paiement_id) or abort(404)
    moi = boutique_connectee() if current_user.is_authenticated else None
    gestion = peut('boutique.gestion_abonnements')
    a_moi = moi is not None and p.boutique_id == moi.id
    if not a_moi and not gestion:
        abort(404)
    return p, a_moi, gestion


@boutique_bp.route('/abonnement/recu/<int:paiement_id>/preuve')
@login_ou_admin
def preuve_abonnement(paiement_id):
    """La capture d'écran / le PDF joint au paiement (jamais public)."""
    p, _, _ = _paiement_visible(paiement_id)
    if not p.preuve_mime or not p.preuve:
        abort(404)
    r = Response(p.preuve, mimetype=p.preuve_mime)
    r.headers['Content-Disposition'] = f'inline; filename="preuve-{p.numero_recu}.' + ('pdf' if p.preuve_mime == 'application/pdf' else 'jpg') + '"'
    r.headers['Cache-Control'] = 'private, max-age=3600'
    r.headers['X-Content-Type-Options'] = 'nosniff'
    return r


@boutique_bp.route('/abonnement/recu/<int:paiement_id>')
@login_ou_admin
def recu_abonnement(paiement_id):
    """Reçu d'un paiement d'abonnement : pour la boutique qui a payé, et pour la boutique gestionnaire."""
    p, a_moi, gestion = _paiement_visible(paiement_id)
    pour_gestionnaire = gestion and not a_moi
    if pour_gestionnaire:
        destinataire = p.boutique                                   # on renvoie le reçu à la boutique cliente
    else:
        destinataire = db.session.get(Boutique, abonnement.GESTIONNAIRE_ID)   # la boutique envoie son reçu à L'UNIK
    lien_recu = url_for('boutique.recu_abonnement', paiement_id=p.id, _external=True)
    texte = abonnement.texte_recu(p, pour_gestionnaire) + f"\nReçu : {lien_recu}"
    lien_wa = msg.lien_whatsapp(destinataire.whatsapp, texte) if destinataire and destinataire.whatsapp else None
    return render_template('boutique/recu_abonnement.html', p=p, fcfa=msg.fcfa, lien_wa=lien_wa, destinataire=destinataire,
                           pour_gestionnaire=pour_gestionnaire, gestion=gestion, nouveau=request.args.get('nouveau'),
                           emetteur=db.session.get(Boutique, abonnement.GESTIONNAIRE_ID))

# ==================== ALERTES : NOUVELLES COMMANDES ====================

@boutique_bp.route('/alertes/abonner', methods=['POST'])
@login_required
def alertes_abonner():
    """Ce téléphone sonnera à chaque nouvelle commande, même application fermée."""
    ok = notifications.abonner_boutique(current_user.id, request.get_json(silent=True),
                                        qui=getattr(current_user, 'nom_utilisateur', None))
    return jsonify(ok=ok), (200 if ok else 400)

@boutique_bp.route('/alertes/tester', methods=['POST'])
@login_required
def alertes_tester():
    """Envoie une alerte d'essai à tous les téléphones abonnés de la boutique."""
    n = notifications.envoyer_boutique(current_user.id, '🔔 Test LivraPlus',
                                       'Les alertes de commande fonctionnent sur ce téléphone.',
                                       url_for('boutique.dashboard'), tag='test')
    return jsonify(ok=n > 0, envoyes=n)

@boutique_bp.route('/api/nouvelles')
@login_required
def api_nouvelles():
    """Interrogé toutes les 30 s par l'espace boutique : son + notification à l'arrivée d'une commande."""
    nouvelles = (Commande.query.filter_by(boutique_id=current_user.id, statut='nouvelle')
                 .order_by(Commande.id.desc()).all())
    derniere = nouvelles[0] if nouvelles else None
    return jsonify(nombre=len(nouvelles), dernier_id=derniere.id if derniere else 0,
                   messages_non_lus=discussions.non_lus_boutique(current_user.id),
                   derniere=None if not derniere else {
                       'numero': derniere.numero, 'client': derniere.client_nom, 'total': msg.fcfa(derniere.total),
                       'lien': url_for('boutique.commande_details', commande_id=derniere.id)})

# ==================== FICHIER CLIENTS ====================

def _tel(numero):
    chiffres = ''.join(c for c in (numero or '') if c.isdigit())
    return chiffres[-8:] if len(chiffres) >= 8 else chiffres   # 8 derniers chiffres : +228 90… = 90…


def _clients():
    """Clients reconstitués à partir des commandes (un client = un numéro de téléphone)."""
    fiches = {}
    for c in Commande.query.filter_by(boutique_id=current_user.id).order_by(Commande.date_commande).all():
        cle = _tel(c.client_telephone)
        if not cle:
            continue
        f = fiches.setdefault(cle, {'cle': cle, 'commandes': 0, 'livrees': 0, 'echecs': 0, 'annulees': 0,
                                    'depense': 0, 'premiere': c.date_commande, 'sources': set()})
        f.update(nom=c.client_nom, telephone=c.client_telephone, adresse=c.client_adresse,
                 zone=c.zone, derniere=c.date_commande)
        f['commandes'] += 1
        f['sources'].add(c.source_libelle)
        if c.statut == 'livree':
            f['livrees'] += 1
            f['depense'] += c.net_articles
        elif c.statut == 'echec':
            f['echecs'] += 1
        elif c.statut == 'annulee':
            f['annulees'] += 1
    return sorted(fiches.values(), key=lambda f: f['derniere'], reverse=True)


@boutique_bp.route('/clients')
@login_required
def clients():
    liste = _clients()
    return render_template('boutique/clients.html', clients=liste, fcfa=msg.fcfa,
                           fideles=sum(1 for f in liste if f['livrees'] >= 3))


@boutique_bp.route('/clients/<cle>')
@login_required
def fiche_client(cle):
    fiche = next((f for f in _clients() if f['cle'] == cle), None)
    if not fiche:
        flash('Client introuvable', 'warning')
        return redirect(url_for('boutique.clients'))
    commandes_client = [c for c in Commande.query.filter_by(boutique_id=current_user.id)
                        .order_by(Commande.date_commande.desc()).all() if _tel(c.client_telephone) == cle]
    articles = {}
    for c in commandes_client:
        if c.statut == 'livree':
            for a in c.articles_json:
                articles[a['nom']] = articles.get(a['nom'], 0) + int(a['quantite'])
    return render_template('boutique/fiche_client.html', f=fiche, commandes=commandes_client, fcfa=msg.fcfa,
                           fidelite=promos.fidelite(boutique_connectee(), cle, 0),
                           articles_preferes=sorted(articles.items(), key=lambda x: -x[1])[:5])


@boutique_bp.route('/api/client')
@login_required
def api_client():
    """Saisie manuelle : retrouve le client à partir de son numéro (nom, adresse, zone)."""
    cle = _tel(request.args.get('tel'))
    if len(cle) < 8:
        return jsonify(trouve=False)
    derniere = next((c for c in Commande.query.filter_by(boutique_id=current_user.id)
                     .order_by(Commande.date_commande.desc()).all() if _tel(c.client_telephone) == cle), None)
    if not derniere:
        return jsonify(trouve=False)
    nb = sum(1 for c in Commande.query.filter_by(boutique_id=current_user.id).all() if _tel(c.client_telephone) == cle)
    fid = promos.fidelite(boutique_connectee(), cle, request.args.get('sous_total', type=float) or 0)
    return jsonify(trouve=True, nom=derniere.client_nom, adresse=derniere.client_adresse,
                   zone_id=derniere.zone_id, commandes=nb,
                   fidelite=(f"🎁 Client fidèle ({fid['livrees']} livrées) : {fid['regle']}, appliqué automatiquement."
                             if fid['regle'] and fid['restant'] == 0 else ''))

# ==================== STATISTIQUES ====================

@boutique_bp.route('/statistiques')
@login_required
def statistiques():
    """Statistiques sur une période libre (date + heure). Une VENTE compte à sa date
    de LIVRAISON (quand l'argent arrive) ; une commande REÇUE compte à sa date de commande."""
    maintenant = datetime.utcnow()
    jours = request.args.get('jours', type=int)

    def lire_moment(valeur):
        for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%d'):
            try:
                return datetime.strptime(valeur or '', fmt)
            except ValueError:
                pass
        return None

    du, au = lire_moment(request.args.get('du')), lire_moment(request.args.get('au'))
    if not du or not au or du >= au:
        jours = jours if jours in (1, 7, 30, 90, 365) else 30
        au = maintenant
        du = (maintenant - timedelta(days=jours - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        jours = None
        if len(request.args.get('au', '')) == 10:      # date sans heure : toute la journée de fin
            au = au + timedelta(days=1) - timedelta(seconds=1)

    base = Commande.query.filter_by(boutique_id=current_user.id)
    recues = base.filter(Commande.date_commande >= du, Commande.date_commande <= au).all()
    livrees = (base.filter(Commande.statut.in_(['livree', 'retournee']),
                           Commande.date_livraison >= du, Commande.date_livraison <= au)
               .order_by(Commande.date_livraison).all())
    echecs = base.filter(Commande.date_echec >= du, Commande.date_echec <= au).all()
    annulees = [c for c in recues if c.statut == 'annulee']

    # Ventes par jour (ou par heure si la période fait 2 jours ou moins)
    par_heure = (au - du) <= timedelta(days=2)
    pas = timedelta(hours=1) if par_heure else timedelta(days=1)
    debut_case = du.replace(minute=0, second=0, microsecond=0) if par_heure else du.replace(hour=0, minute=0, second=0, microsecond=0)
    cases = {}
    t = debut_case
    while t <= au and len(cases) < 400:
        cases[t.strftime('%d/%m %Hh' if par_heure else '%d/%m')] = 0
        t += pas
    for c in livrees:
        cle = c.date_livraison.strftime('%d/%m %Hh' if par_heure else '%d/%m')
        if cle in cases:
            cases[cle] += c.net_articles

    def regrouper(cle):
        groupes = {}
        for c in livrees:
            nom = cle(c)
            g = groupes.setdefault(nom, {'nom': nom, 'livrees': 0, 'ventes': 0, 'frais': 0, 'delais': [], 'echecs': 0})
            g['livrees'] += 1
            g['ventes'] += c.net_articles
            g['frais'] += c.frais_livraison or 0
            if c.date_livraison and c.date_depart and c.date_livraison >= c.date_depart:
                g['delais'].append((c.date_livraison - c.date_depart).total_seconds() / 3600)
        for c in echecs:
            nom = cle(c)
            groupes.setdefault(nom, {'nom': nom, 'livrees': 0, 'ventes': 0, 'frais': 0, 'delais': [], 'echecs': 0})['echecs'] += 1
        for g in groupes.values():
            g['delai'] = sum(g['delais']) / len(g['delais']) if g['delais'] else None
        return sorted(groupes.values(), key=lambda g: -g['ventes'])

    # Articles vendus + bénéfice (prix d'achat noté à la vente, sinon celui de la fiche article)
    pa_actuel = {a.id: a.prix_achat for a in Article.query.filter_by(boutique_id=current_user.id).all()}
    top = {}
    benefice = {'marge': 0, 'cout': 0, 'ventes_couvertes': 0, 'lignes_sans': 0, 'lignes': 0}
    for c in livrees:
        ratio = (c.net_articles / c.sous_total) if c.sous_total else 1      # part de la remise
        for a in c.articles_json:
            q = int(a['quantite'])
            t2 = top.setdefault(a['nom'], {'nom': a['nom'], 'numero': a.get('numero'), 'quantite': 0, 'montant': 0,
                                           'marge': 0, 'marge_connue': True})
            t2['quantite'] += q
            t2['montant'] += a['prix'] * q
            pa = a.get('pa') if a.get('pa') is not None else pa_actuel.get(a.get('article_id'))
            benefice['lignes'] += 1
            if pa is None:
                benefice['lignes_sans'] += 1
                t2['marge_connue'] = False
                continue
            recette = a['prix'] * q * ratio
            benefice['marge'] += recette - pa * q
            benefice['cout'] += pa * q
            benefice['ventes_couvertes'] += recette
            t2['marge'] += recette - pa * q
    benefice['taux'] = round(100 * benefice['marge'] / benefice['ventes_couvertes']) if benefice['ventes_couvertes'] else None

    # Vente au comptoir / en ligne, et vendeurs (comme dans Ma Boutik)
    comptoir_l = [c for c in livrees if c.source == 'comptoir']
    en_ligne_l = [c for c in livrees if c.source != 'comptoir']
    canaux = {
        'comptoir': {'nb': len(comptoir_l), 'ventes': sum(c.net_articles for c in comptoir_l),
                     'articles': sum(int(a['quantite']) for c in comptoir_l for a in c.articles_json)},
        'en_ligne': {'nb': len(en_ligne_l), 'ventes': sum(c.net_articles for c in en_ligne_l),
                     'articles': sum(int(a['quantite']) for c in en_ligne_l for a in c.articles_json)},
    }
    for k in canaux.values():
        k['ticket'] = k['ventes'] / k['nb'] if k['nb'] else 0
    vendeurs_st = {}
    for c in comptoir_l:
        v = vendeurs_st.setdefault(c.saisie_par or 'Boutique', {'nom': c.saisie_par or 'Boutique', 'nb': 0, 'ventes': 0, 'articles': 0, 'credit': 0})
        v['nb'] += 1
        v['ventes'] += c.net_articles
        v['articles'] += sum(int(a['quantite']) for a in c.articles_json)
        v['credit'] += c.reste_du or 0

    # Caisse sur la même période (pour comparer avec les ventes)
    mouvements = (MouvementCaisse.query.filter(MouvementCaisse.boutique_id == current_user.id,
                                               MouvementCaisse.date >= du, MouvementCaisse.date <= au).all())
    caisse_periode = {
        'encaisse': sum(m.montant for m in mouvements if m.type in ('versement', 'vente_directe', 'creance')),
        'charges': -sum(m.montant for m in mouvements if m.type == 'charge'),
        'autres_sorties': -sum(m.montant for m in mouvements if m.montant < 0 and m.type != 'charge'),
        'apports': sum(m.montant for m in mouvements if m.type == 'apport'),
        'solde_periode': sum(m.montant for m in mouvements),
    }
    caisse_periode['nette'] = caisse_periode['encaisse'] - caisse_periode['charges']
    charges_cat = {}
    for m in mouvements:
        if m.type == 'charge':
            charges_cat[m.categorie or 'Divers'] = charges_cat.get(m.categorie or 'Divers', 0) - m.montant
    chez_livreurs = sum(caisse.a_remettre(c) for c in livrees if c.livreur_id and not c.reglee)

    delais = [(c.date_livraison - c.date_depart).total_seconds() / 3600 for c in livrees
              if c.date_livraison and c.date_depart and c.date_livraison >= c.date_depart]
    terminees = len(livrees) + len(echecs)
    resume = {
        'recues': len(recues),
        'livrees': len(livrees),
        'taux': round(100 * len(livrees) / terminees) if terminees else None,
        'ventes': sum(c.net_articles for c in livrees),
        'brut': sum(c.sous_total for c in livrees),
        'remises': sum(c.remise or 0 for c in livrees),
        'frais': sum(c.frais_livraison or 0 for c in livrees),
        'encaisse_clients': sum(c.total for c in livrees),
        'panier': (sum(c.net_articles for c in livrees) / len(livrees)) if livrees else 0,
        'delai': (sum(delais) / len(delais)) if delais else None,
        'echecs': len(echecs),
        'annulees': len(annulees),
        'clients': len({_tel(c.client_telephone) for c in recues + livrees}),
        'chez_livreurs': chez_livreurs,
    }
    contexte = dict(jours=jours, du=du, au=au, resume=resume, fcfa=msg.fcfa, par_heure=par_heure,
                    jours_labels=list(cases.keys()), jours_valeurs=list(cases.values()),
                    top=sorted(top.values(), key=lambda t: -t['montant']),
                    par_zone=regrouper(lambda c: c.zone.nom if c.zone else 'Sans zone'),
                    par_livreur=regrouper(lambda c: c.livre_par_nom if c.statut in ('livree', 'retournee')
                                          else (c.livreur.nom if c.livreur else 'Boutique')),
                    par_source=regrouper(lambda c: c.source_libelle),
                    livrees=livrees, echecs=echecs, annulees=annulees,
                    caisse_periode=caisse_periode, charges_cat=sorted(charges_cat.items(), key=lambda x: -x[1]),
                    benefice=benefice, canaux=canaux, vendeurs_st=sorted(vendeurs_st.values(), key=lambda v: -v['ventes']),
                    creances_du=creances.total_du(current_user.id),
                    maintenant=maintenant, boutique=current_user,
                    cl=stats_avancees.classements(recues, livrees, echecs, zones_actives()))
    if request.args.get('imprimer'):
        return render_template('boutique/statistiques_impression.html', **contexte)
    return render_template('boutique/statistiques.html', **contexte)

# ==================== CODES PROMO ====================

@boutique_bp.route('/promos', methods=['GET', 'POST'])
@login_required
def codes_promo():
    if request.method == 'POST':
        code = promos.normaliser_code(request.form.get('code'))
        valeur = lire_prix(request.form.get('valeur'))
        type_promo = 'montant' if request.form.get('type') == 'montant' else 'pourcentage'
        if not code or not valeur or (type_promo == 'pourcentage' and valeur > 100):
            flash('Code et réduction valides obligatoires (pourcentage entre 1 et 100)', 'danger')
        elif CodePromo.query.filter_by(boutique_id=current_user.id, code=code).first():
            flash(f'Le code {code} existe déjà', 'danger')
        else:
            date_fin = _lire_date(request.form.get('date_fin'))
            db.session.add(CodePromo(
                boutique_id=current_user.id, code=code, type=type_promo, valeur=valeur,
                minimum=lire_prix(request.form.get('minimum')) or None,
                min_articles=request.form.get('min_articles', type=int) or None,
                date_fin=date_fin.date() if date_fin else None,
                utilisations_max=request.form.get('utilisations_max', type=int) or None,
                affiche=bool(request.form.get('affiche')),
                une_fois_par_client=bool(request.form.get('une_fois_par_client')),
            ))
            db.session.commit()
            flash(f'Code {code} créé', 'success')
        return redirect(url_for('boutique.codes_promo'))

    codes = CodePromo.query.filter_by(boutique_id=current_user.id).order_by(CodePromo.actif.desc(), CodePromo.created_at.desc()).all()
    remises = dict(db.session.query(Commande.code_promo, db.func.sum(Commande.remise))
                   .filter(Commande.boutique_id == current_user.id, Commande.code_promo.isnot(None),
                           Commande.statut != 'annulee').group_by(Commande.code_promo).all())
    b = boutique_connectee()
    seuil = b.fidelite_seuil or 5
    eligibles = sum(1 for f in _clients() if f['livrees'] >= seuil) if b.fidelite_actif else 0
    return render_template('boutique/promos.html', codes=codes, remises=remises, fcfa=msg.fcfa, b=b,
                           regle_fidelite=promos.regle_fidelite(b), clients_eligibles=eligibles,
                           remise_fidelite=remises.get(promos.CODE_FIDELITE, 0),
                           nb_fidelite=Commande.query.filter_by(boutique_id=current_user.id, code_promo=promos.CODE_FIDELITE).filter(Commande.statut != 'annulee').count(),
                           aujourdhui=datetime.utcnow().strftime('%Y-%m-%d'))


@boutique_bp.route('/promos/fidelite', methods=['POST'])
@login_required
def regler_fidelite():
    b = boutique_connectee()
    f = request.form
    seuil = f.get('seuil', type=int)
    valeur = lire_prix(f.get('valeur'))
    type_r = 'montant' if f.get('type') == 'montant' else 'pourcentage'
    actif = f.get('actif') == '1'
    if actif and (not seuil or seuil < 1 or not valeur or (type_r == 'pourcentage' and valeur > 100)):
        flash('Indiquez un nombre de commandes (1 ou plus) et une réduction valide (pourcentage entre 1 et 100).', 'danger')
        return redirect(url_for('boutique.codes_promo') + '#fidelite')
    b.fidelite_actif = actif
    if seuil:
        b.fidelite_seuil = seuil
    if valeur:
        b.fidelite_valeur, b.fidelite_type = valeur, type_r
    b.fidelite_mode = 'palier' if f.get('mode') == 'palier' else 'toutes'
    b.fidelite_minimum = lire_prix(f.get('minimum')) or None
    db.session.commit()
    flash(f'Fidélité activée : {promos.regle_fidelite(b)}' if b.fidelite_actif else 'Réduction fidélité désactivée', 'success')
    return redirect(url_for('boutique.codes_promo') + '#fidelite')


@boutique_bp.route('/promos/<int:promo_id>', methods=['POST'])
@login_required
def modifier_code_promo(promo_id):
    promo = CodePromo.query.filter_by(id=promo_id, boutique_id=current_user.id).first_or_404()
    if 'actif' in request.form:
        promo.actif = request.form['actif'] == '1'
    if 'affiche' in request.form:
        promo.affiche = request.form['affiche'] == '1'
    db.session.commit()
    flash(f"Code {promo.code} {'activé' if promo.actif else 'désactivé'}" + (' · annoncé dans le catalogue' if promo.affiche and promo.actif else ''), 'success')
    return redirect(url_for('boutique.codes_promo'))

# ==================== LIVRAISONS (suivi) ====================

@boutique_bp.route('/livraisons')
@login_required
def livraisons():
    """Tableau des livraisons : en cours, à relancer, livrées (historique), par livreur."""
    onglet = request.args.get('onglet', 'en_cours')
    base = Commande.query.filter_by(boutique_id=current_user.id)
    maintenant = datetime.utcnow()
    debut_jour = maintenant.replace(hour=0, minute=0, second=0, microsecond=0)

    en_cours = base.filter_by(statut='en_livraison').order_by(Commande.date_depart).all()
    a_relancer = base.filter_by(statut='echec').order_by(Commande.date_echec.desc()).all()

    # Historique des livraisons terminées, filtrable
    jours = request.args.get('jours', 7, type=int)
    jours = jours if jours in (1, 7, 30, 90, 365) else 7
    livreur_id = request.args.get('livreur', type=int)
    historique_q = base.filter(Commande.statut.in_(['livree', 'retournee']),
                               Commande.date_livraison >= debut_jour - timedelta(days=jours - 1))
    if livreur_id:
        historique_q = historique_q.filter_by(livreur_id=livreur_id)
    livrees = historique_q.order_by(Commande.date_livraison.desc()).limit(500).all()

    # Par livreur
    livreurs_liste = Livreur.query.filter_by(boutique_id=current_user.id).order_by(Livreur.actif.desc(), Livreur.nom).all()
    bilan = []
    for l in livreurs_liste:
        cmds = base.filter_by(livreur_id=l.id)
        livrees_jour = cmds.filter(Commande.statut == 'livree', Commande.date_livraison >= debut_jour,
                                   db.or_(Commande.livre_par.is_(None), Commande.livre_par != 'boutique')).all()
        non_reglees = cmds.filter(Commande.statut.in_(['livree', 'retournee']), Commande.reglee.is_(False)).all()
        bilan.append({'livreur': l, 'en_cours': cmds.filter_by(statut='en_livraison').count(),
                      'livrees_jour': len(livrees_jour), 'echecs': cmds.filter_by(statut='echec').count(),
                      'a_remettre': sum(caisse.a_remettre(c) for c in non_reglees)})
    return render_template('boutique/livraisons.html', onglet=onglet, en_cours=en_cours, a_relancer=a_relancer,
                           livrees=livrees, bilan=bilan, livreurs=livreurs_liste, jours=jours, livreur_id=livreur_id,
                           maintenant=maintenant, fcfa=msg.fcfa,
                           livrees_jour=base.filter(Commande.statut == 'livree', Commande.date_livraison >= debut_jour).count())


# Espace Mixx & Flooz (routes dans momo_routes.py, ajoutées à ce blueprint)
import momo_routes  # noqa: E402,F401
import live_routes  # noqa: E402,F401  (studio des lives + application publique)
import moderation_routes  # noqa: E402,F401  (règles, signalements, sanctions, modération)
import confiance_routes  # noqa: E402,F401  (avis clients, vérification d'identité)
import live_videos  # noqa: E402,F401  (fil des vidéos LivraLive, comme TikTok)
import publications  # noqa: E402,F401  (fil façon TikTok : publications des boutiques)
