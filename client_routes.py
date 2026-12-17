import hashlib
from datetime import datetime, timedelta
from urllib.parse import quote

from flask import (Blueprint, Response, abort, after_this_request, flash, jsonify, redirect,
                   current_app, render_template, request, session, url_for)

import caisse
import messages_whatsapp as msg
from zones_detection import zone_pour_adresse, index_quartiers
from creneaux import creneaux_disponibles, lire_creneau, AUTRE as CRENEAU_AUTRE
import promos
import notifications
import discussions
import suivi_gps
from utils import enregistrer_photo
import stock
import demandes
import modules_boutique
import lives
import lives_vente
import lives_vente
from models import db, Boutique, Article, Commande, Photo, Zone, Livreur, enregistrer_avec_numero

client_bp = Blueprint('client', __name__)


def nombre_articles(panier):
    return sum(item['quantite'] for item in panier.values())


def total_panier(panier):
    return sum(item['prix'] * item['quantite'] for item in panier.values())


def lire_coordonnee(valeur, limite):
    try:
        v = float(valeur)
        return v if -limite <= v <= limite else None
    except (TypeError, ValueError):
        return None


def boutique_du_panier(panier):
    for item in panier.values():
        return db.session.get(Boutique, item.get('boutique_id'))
    return None


@client_bp.before_request
def catalogue_actif():
    """Catalogue public (/c/<code>…) indisponible si la boutique n'a pas le module « Catalogue en ligne »."""
    code = (request.view_args or {}).get('code')
    if code and request.url_rule and request.url_rule.rule.startswith('/c/<code>'):
        b = Boutique.query.filter_by(lien_public=code).first()
        if b and 'catalogue' not in modules_boutique.actifs(b):
            return render_template('client/lien_invalide.html'), 404
        import moderation
        if b and moderation.compte_bloque(b):
            return render_template('client/lien_invalide.html'), 404
    return None


@client_bp.app_context_processor
def injecter_panier():
    panier = session.get('panier', {})
    return {'panier_quantite': nombre_articles(panier), 'panier_total': total_panier(panier)}

# ==================== PHOTOS (stockées dans la base Neon) ====================

@client_bp.route('/photo/<int:photo_id>')
def photo(photo_id):
    photo = db.session.get(Photo, photo_id)
    if not photo:
        abort(404)
    reponse = Response(photo.donnees, mimetype=photo.mime)
    # Une photo n'est jamais modifiée (une nouvelle = un nouvel id) : cache long
    reponse.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    return reponse

@client_bp.route('/video/<int:video_id>')
def video(video_id):
    """Vidéo d'article, lue par morceaux (iPhone, reprise de lecture)."""
    import videos
    return videos.servir(video_id)

# ==================== ACCUEIL & SELECTION BOUTIQUE ====================

def boutique_visitee():
    """Boutique dont le client a ouvert le lien secret (sinon None)."""
    boutique_id = session.get('last_boutique_id')
    boutique = db.session.get(Boutique, boutique_id) if boutique_id else None
    return boutique if boutique and boutique.active else None


@client_bp.route('/')
def accueil():
    # Un client ne revient que vers la boutique dont il a reçu le lien.
    # Jamais de redirection vers « une boutique au hasard » : sans lien, pas de catalogue.
    boutique = boutique_visitee()
    if boutique:
        return redirect(url_for('client.catalogue', code=boutique.lien_public))
    return redirect(url_for('boutique.connexion'))

@client_bp.route('/c/<code>')
def catalogue(code):
    boutique = Boutique.query.filter_by(lien_public=code).first()
    if not boutique or not boutique.active:
        session.pop('last_boutique_id', None)
        return render_template('client/lien_invalide.html'), 404

    session['last_boutique_id'] = boutique.id
    boutique_id = boutique.id
    from datetime import date
    promos_affichees = [p for p in boutique.codes_promo if p.actif and p.affiche
                        and (not p.date_fin or p.date_fin >= date.today())
                        and (not p.utilisations_max or p.utilisations < p.utilisations_max)]
    articles = (Article.query.filter_by(boutique_id=boutique_id, archive=False, en_ligne=True)
                .order_by(Article.created_at.desc()).all())
    reserves = stock.reserves(boutique_id)
    for a in articles:
        a.disponible = stock.disponible(a, None, reserves)
        a.donnees_client = a.donnees_variantes(reserves) if a.options else None

    mes_commandes = commandes_du_telephone(boutique)
    en_cours = [c for c in mes_commandes if c.statut in ('nouvelle', 'confirmee', 'en_livraison', 'echec')]

    # Vue « fil » (photos et vidéos plein écran, comme TikTok) par défaut ; le client peut passer en liste
    vue = request.args.get('vue')
    if vue in ('fil', 'liste'):
        session['vue_catalogue'] = vue
    if session.get('vue_catalogue', current_app.config.get('CATALOGUE_VUE', 'fil')) == 'fil' and articles:
        return render_template('client/fil.html', boutique=boutique, fiches=_fiches_fil(boutique, articles),
                               en_cours=en_cours, mes_commandes=mes_commandes, promos_affichees=promos_affichees,
                               depart=request.args.get('a', type=int), cle_push=notifications.cles_vapid()[0],
                               commentaires='live' in modules_boutique.actifs(boutique),
                               whatsapp=msg.numero_wa(boutique.whatsapp) if boutique.whatsapp else None)
    return render_template('client/catalogue.html',
                           mes_commandes=mes_commandes, en_cours=en_cours,
                           promos_affichees=promos_affichees,
                           boutique=boutique,
                           articles=articles,
                           cle_push=notifications.cles_vapid()[0],
                           client=client_connu(),
                           panier=session.get('panier', {}))

def _cle_visiteur():
    """Identifiant anonyme du téléphone (le même que pour les lives et les vidéos LivraLive)."""
    if not session.get('lv_cle'):
        import secrets
        session['lv_cle'] = secrets.token_hex(8)
    return session['lv_cle']


def _fiches_fil(boutique, articles):
    """Ce que le fil montre de chaque article : photos ou vidéo, prix, choix, j'aime."""
    from models import VideoLike
    ids = [a.id for a in articles]
    nb = dict(db.session.query(VideoLike.article_id, db.func.count(VideoLike.id))
              .filter(VideoLike.article_id.in_(ids)).group_by(VideoLike.article_id).all()) if ids else {}
    cle = session.get('lv_cle')
    aimes = {r[0] for r in db.session.query(VideoLike.article_id).filter(VideoLike.article_id.in_(ids), VideoLike.cle == cle)} if cle and ids else set()
    fiches = []
    for a in articles:
        epuise = a.disponible is not None and a.disponible <= 0 and not a.suit_variantes
        fiches.append({'id': a.id, 'numero': a.numero, 'nom': a.nom, 'prix': a.prix,
                       'description': (a.description or '')[:600], 'categorie': (a.categorie or '').strip(),
                       'photos': [p for p in (a.photos_urls or []) if p], 'video': a.video_url,
                       'options': a.options or {}, 'variantes': a.donnees_client, 'epuise': epuise,
                       'reste': a.disponible if a.disponible is not None and 0 < a.disponible <= 3 else None,
                       'likes': nb.get(a.id, 0), 'aime': a.id in aimes})
    return fiches


@client_bp.route('/c/<code>/aimer/<int:article_id>', methods=['POST'])
def aimer_article(code, article_id):
    """J'aime (cœur) sur un article du fil : un par téléphone, on peut l'enlever."""
    from models import VideoLike
    boutique = _boutique_du_lien(code)
    a = db.session.get(Article, article_id)
    if not a or a.boutique_id != boutique.id or a.archive or not a.en_ligne:
        abort(404)
    cle = _cle_visiteur()
    like = VideoLike.query.filter_by(article_id=a.id, cle=cle).first()
    if like:
        db.session.delete(like)
    else:
        db.session.add(VideoLike(article_id=a.id, cle=cle))
    db.session.commit()
    return jsonify(aime=not like, likes=VideoLike.query.filter_by(article_id=a.id).count())


def _boutique_du_lien(code):
    boutique = Boutique.query.filter_by(lien_public=code).first()
    if not boutique or not boutique.active:
        abort(404)
    return boutique


@client_bp.route('/c/<code>/nouveautes/abonner', methods=['POST'])
def nouveautes_abonner(code):
    """Le client veut être prévenu des nouveaux articles de cette boutique."""
    boutique = _boutique_du_lien(code)
    telephone = (client_connu() or {}).get('telephone')
    return jsonify(ok=notifications.abonner_nouveautes(boutique.id, request.get_json(silent=True), telephone))


@client_bp.route('/c/<code>/nouveautes/desabonner', methods=['POST'])
def nouveautes_desabonner(code):
    boutique = _boutique_du_lien(code)
    notifications.desabonner_nouveautes(boutique.id, (request.get_json(silent=True) or {}).get('endpoint'))
    return jsonify(ok=True)


@client_bp.route('/c/<code>/nouveautes/etat', methods=['POST'])
def nouveautes_etat(code):
    """Ce téléphone est-il abonné aux nouveautés de cette boutique ?"""
    from models import AbonnementNouveautes
    boutique = _boutique_du_lien(code)
    endpoint = (request.get_json(silent=True) or {}).get('endpoint') or ''
    return jsonify(abonne=AbonnementNouveautes.query.filter_by(boutique_id=boutique.id, endpoint=endpoint).first() is not None)


@client_bp.route('/c/<code>/demande', methods=['POST'])
def demande_article(code):
    """Article épuisé : le client laisse un message et sera prévenu de son retour."""
    boutique = _boutique_du_lien(code)
    d = request.get_json(silent=True) or {}
    try:
        article_id = int(d.get('article_id') or 0)
    except (TypeError, ValueError):
        article_id = 0
    article = db.session.get(Article, article_id)
    if not article or article.boutique_id != boutique.id or article.archive or not article.en_ligne:
        return jsonify(ok=False, message='Article introuvable'), 404
    if article.stock is None:
        return jsonify(ok=False, message="Cet article n'est pas épuisé : ajoutez-le au panier."), 400
    # Variante : seulement si le client a tout choisi (sinon « peu importe »)
    choix = d.get('choix') if isinstance(d.get('choix'), dict) else {}
    libelle = cle = None
    if article.options and all(choix.get(o) for o in article.options):
        try:
            libelle, cle = article.choisir(choix)
        except ValueError:
            libelle = cle = None
    if stock.disponible(article, cle if article.suit_variantes else None, stock.reserves(boutique.id)) > 0:
        return jsonify(ok=False, disponible=True,
                       message='Bonne nouvelle : il est disponible ! Ajoutez-le directement au panier.'), 409
    try:
        quantite = int(d.get('quantite') or 1)
    except (TypeError, ValueError):
        quantite = 1
    demande, erreur = demandes.enregistrer(boutique, article, cle, libelle, d.get('nom'), d.get('telephone'),
                                           d.get('message'), quantite, d.get('abo'))
    if erreur:
        return jsonify(ok=False, message=erreur), 400
    return jsonify(ok=True, notifiable=demande.notifiable, designation=demande.designation)


@client_bp.route('/api/synchro/maboutik', methods=['POST'])
def synchro_maboutik():
    """Ma Boutik envoie ses mouvements de stock (clé de la boutique dans l'en-tête Authorization)."""
    import synchro_maboutik as sm
    cle = (request.headers.get('Authorization') or '').removeprefix('Bearer ').strip()
    boutique = sm.boutique_de_la_cle(cle)
    if not boutique:
        return jsonify(ok=False, erreur='Clé invalide'), 401
    d = request.get_json(silent=True) or {}
    return jsonify(ok=True, resultats=sm.appliquer(boutique, d.get('evenements')))


@client_bp.route('/c/<code>/article/<int:numero>')
def voir_article(code, numero):
    """Toutes les photos d'un article, celle choisie par le client mise en avant (?photo=2)."""
    boutique = Boutique.query.filter_by(lien_public=code).first()
    if not boutique or not boutique.active:
        return render_template('client/lien_invalide.html'), 404
    article = Article.query.filter_by(boutique_id=boutique.id, numero=numero).first_or_404()
    photos = [p for p in (article.photos_urls or []) if p]
    choisie = request.args.get('photo', type=int)
    choisie = choisie if choisie and 1 <= choisie <= len(photos) else None
    return render_template('client/article.html', boutique=boutique, article=article, photos=photos, choisie=choisie)

@client_bp.route('/api/panier')
def api_panier():
    """État du panier (le catalogue le relit quand on revient en arrière après une commande)."""
    panier = session.get('panier', {})
    return jsonify(panier_count=nombre_articles(panier), panier_total=total_panier(panier))

# ==================== GESTION DU PANIER ====================

@client_bp.route('/ajouter_panier', methods=['POST'])
def ajouter_panier():
    article = Article.query.get_or_404(request.form.get('article_id', type=int))
    quantite = max(1, min(request.form.get('quantite', 1, type=int) or 1, 999))
    veut_json = request.accept_mimetypes.best == 'application/json'

    # On ne commande que dans la boutique dont on a ouvert le lien
    visitee = boutique_visitee()
    reserves = stock.reserves(article.boutique_id)
    dispo_article = stock.disponible(article, None, reserves)
    epuise = dispo_article is not None and dispo_article <= 0
    if article.archive or not lives.visible(article) or epuise or not visitee or article.boutique_id != visitee.id:
        if veut_json:
            return jsonify(success=False, message='Article épuisé' if epuise else 'Article indisponible'), 400
        flash('Article indisponible', 'danger')
        return redirect(url_for('client.accueil'))

    panier = session.get('panier', {})
    # Un panier = une seule boutique (une commande part vers un seul WhatsApp)
    if any(item.get('boutique_id') != article.boutique_id for item in panier.values()):
        panier = {}

    # Choix du client (taille, couleur…) : chaque combinaison est une ligne du panier
    try:
        choix, variante = article.choisir({o: request.form.get(f'option_{o}') for o in (article.options or {})})
    except ValueError as e:
        if veut_json:
            return jsonify(success=False, message=str(e)), 400
        flash(str(e), 'danger')
        return redirect(url_for('client.catalogue', code=visitee.lien_public))
    # Stock encore disponible (la variante choisie, ou l'article) moins ce qui est déjà dans le panier
    dispo = stock.disponible(article, variante, reserves)
    if dispo is not None:
        par_variante = bool(variante and article.suit_variantes)
        deja = sum(int(i['quantite']) for i in panier.values()
                   if i.get('article_id') == article.id and (not par_variante or i.get('variante') == variante))
        if deja + quantite > dispo:
            nom = choix or article.nom
            message = (f'{nom} : épuisé pour le moment' if dispo <= 0 else
                       f'{nom} : il n\'en reste que {dispo}' + (f' (déjà {deja} dans votre panier)' if deja else ''))
            if veut_json:
                return jsonify(success=False, message=message), 400
            flash(message, 'danger')
            return redirect(url_for('client.catalogue', code=visitee.lien_public))
    # Photo affichée quand le client a ajouté l'article (ex. le modèle rouge parmi 4 photos)
    photos = [p for p in (article.photos_urls or []) if p]
    index_photo = request.form.get('photo_index', 0, type=int) or 0
    index_photo = index_photo if 0 <= index_photo < len(photos) else 0
    if variante:
        # La photo associée au choix (ex. la chaussure noire) l'emporte
        photos_valeurs = article.photos_valeurs()
        for option, valeur in article.choix_de_cle(variante).items():
            if photos_valeurs.get(option, {}).get(valeur) is not None:
                index_photo = photos_valeurs[option][valeur]
                break
    cle = str(article.id) + (('-' + hashlib.md5(choix.encode()).hexdigest()[:8]) if choix else '') \
        + (f'-p{index_photo}' if index_photo else '')
    # Prix flash d'un live en cours (le client regarde le live) : ligne à part, au prix flash
    flash_live = lives_vente.flash_pour(session.get('live_id'), article)
    if flash_live:
        live_f, f = flash_live
        erreur_flash = lives_vente.consommer_flash(live_f, quantite)
        if erreur_flash:
            if veut_json:
                return jsonify(success=False, message=erreur_flash), 400
            flash(erreur_flash, 'danger')
            return redirect(url_for('client.catalogue', code=visitee.lien_public))
        cle += '-flash'
    if cle in panier:
        panier[cle]['quantite'] += quantite
    else:
        panier[cle] = {
            'nom': article.nom + (f' ({choix})' if choix else ''),
            'options': choix or None,
            'variante': variante,
            'prix': article.prix_de(variante),
            'quantite': quantite,
            'boutique_id': article.boutique_id,
            'article_id': article.id,
            'numero': article.numero,
            'photo': photos[index_photo] if photos else None,
            'photo_num': index_photo + 1 if len(photos) > 1 else None,   # n° de la photo choisie (sur plusieurs)
            'photos_total': len(photos),
        }
        if flash_live:
            panier[cle]['prix'] = flash_live[1]['prix']
            panier[cle]['flash'] = {'live_id': flash_live[0].id,
                                    'jusqua': (flash_live[1]['fin_dt'] + lives_vente.GARDE_FLASH).isoformat()}

    session['panier'] = panier
    session.modified = True

    if veut_json:
        return jsonify(success=True, panier_count=nombre_articles(panier), panier_total=total_panier(panier))
    flash(f'{article.nom} ajouté au panier', 'success')
    return redirect(url_for('client.catalogue', code=visitee.lien_public))

def rafraichir_panier(panier):
    """Revérifie le panier avant d'afficher ou de commander : article retiré de la vente,
    prix changé, stock insuffisant. Renvoie (panier corrigé, messages pour le client)."""
    messages, propre = [], {}
    for cle, item in panier.items():
        article = db.session.get(Article, item.get('article_id')) if item.get('article_id') else None
        if not article or article.archive or not lives.visible(article) or article.boutique_id != item.get('boutique_id'):
            messages.append(f"« {item['nom']} » n'est plus en vente : retiré de votre panier.")
            continue
        variante = item.get('variante')
        if variante and variante not in dict(article.combinaisons()):
            messages.append(f"« {item['nom']} » n'est plus proposé dans ce choix : retiré de votre panier.")
            continue
        prix = article.prix_de(variante)
        if item.get('flash'):                                   # prix flash du live : gardé le temps de commander
            try:
                if datetime.utcnow() < datetime.fromisoformat(item['flash']['jusqua']):
                    prix = float(item['prix'])
            except (KeyError, ValueError, TypeError):
                pass
        if abs(prix - float(item['prix'])) > 0.001:
            messages.append(f"Le prix de « {item['nom']} » a changé : {msg.fcfa(prix)} (au lieu de {msg.fcfa(item['prix'])}).")
            item = dict(item, prix=prix)
        propre[cle] = item
    # Stock : quantités ramenées à ce qui reste (les commandes déjà passées sont servies d'abord)
    if propre:
        reserves = stock.reserves(next(iter(propre.values()))['boutique_id'])
        groupes = {}
        for cle, item in propre.items():
            article = db.session.get(Article, item['article_id'])
            par_variante = bool(item.get('variante') and article.suit_variantes)
            groupes.setdefault((article.id, item.get('variante') if par_variante else None), []).append(cle)
        for (article_id, variante), cles in groupes.items():
            article = db.session.get(Article, article_id)
            reste = stock.disponible(article, variante, reserves)
            if reste is None:
                continue
            for cle in cles:
                item = propre[cle]
                if int(item['quantite']) > max(reste, 0):
                    if reste <= 0:
                        messages.append(f"« {item['nom']} » est épuisé : retiré de votre panier.")
                        del propre[cle]
                        continue
                    messages.append(f"« {item['nom']} » : il n'en reste que {reste}, quantité ajustée.")
                    propre[cle] = item = dict(item, quantite=reste)
                reste -= int(item['quantite'])
    return propre, messages


def _appliquer_rafraichissement():
    """Corrige le panier en session et affiche les messages ; renvoie le panier."""
    panier, messages = rafraichir_panier(session.get('panier', {}))
    if messages:
        session['panier'] = panier
        session.modified = True
        for m in messages:
            flash(m, 'warning')
    return panier, bool(messages)


@client_bp.route('/panier')
def voir_panier():
    panier, _ = _appliquer_rafraichissement()
    total = sum(item['prix'] * item['quantite'] for item in panier.values())
    boutique = boutique_du_panier(panier)
    if not boutique and session.get('last_boutique_id'):
        boutique = db.session.get(Boutique, session['last_boutique_id'])

    return render_template('client/panier.html', panier=panier, total=total, boutique=boutique)

@client_bp.route('/modifier_quantite/<cle>', methods=['POST'])
def modifier_quantite(cle):
    panier = session.get('panier', {})
    if cle in panier:
        quantite = request.form.get('quantite', 1, type=int) or 0
        if quantite <= 0:
            del panier[cle]
        else:
            panier[cle]['quantite'] = min(quantite, 999)
            panier, messages = rafraichir_panier(panier)
            for m in messages:
                flash(m, 'warning')
        session['panier'] = panier
        session.modified = True
    return redirect(url_for('client.voir_panier'))

@client_bp.route('/retirer_panier/<cle>')
def retirer_panier(cle):
    panier = session.get('panier', {})

    if cle in panier:
        del panier[cle]
        session['panier'] = panier
        session.modified = True
        flash('Article retiré du panier', 'info')

    return redirect(url_for('client.voir_panier'))

@client_bp.route('/vider_panier')
def vider_panier():
    session.pop('panier', None)
    flash('Panier vidé', 'info')

    return redirect(url_for('client.accueil'))

# ==================== VALIDATION COMMANDE & WHATSAPP ====================

def _message_commande(commande):
    b = commande.boutique
    return msg.nouvelle_commande_boutique(
        commande, racine=request.url_root.rstrip('/'),
        lien_article=lambda item: url_for('client.voir_article', code=b.lien_public, numero=item['numero'],
                                          photo=item['photo_num'], _external=True))


@client_bp.route('/valider_commande', methods=['GET', 'POST'])
def valider_commande():
    panier, change = _appliquer_rafraichissement()
    if change and request.method == 'POST':
        # Le client doit voir le nouveau total avant de commander
        return redirect(url_for('client.valider_commande') if panier else url_for('client.voir_panier'))

    if not panier:
        flash('Votre panier est vide', 'warning')
        return redirect(url_for('client.accueil'))

    boutique = boutique_du_panier(panier)
    if not boutique or not boutique.active:
        session.pop('panier', None)
        flash('Boutique non disponible', 'danger')
        return redirect(url_for('client.accueil'))

    total = sum(item['prix'] * item['quantite'] for item in panier.values())

    if request.method == 'GET':
        client = client_connu()
        return render_template('client/commande.html', panier=panier, total=total, boutique=boutique, client=client,
                               fidelite=promos.fidelite(boutique, client.get('telephone'), total),
                               zones=[z for z in boutique.zones if z.active and not z.est_retrait],
                               index_quartiers=index_quartiers([z for z in boutique.zones if z.active and not z.est_retrait]),
                               creneaux=creneaux_disponibles() + [CRENEAU_AUTRE])

    client_nom = (request.form.get('client_nom') or '').strip()
    client_telephone = (request.form.get('client_telephone') or '').strip()
    client_adresse = (request.form.get('client_adresse') or '').strip()
    instructions = (request.form.get('instructions') or '').strip()
    # Le client vient lui-même chercher sa commande à la boutique
    retrait = boutique.zone_retrait if request.form.get('mode_reception') == 'retrait' else None
    if retrait:
        client_adresse = 'Retrait en boutique' + (f' ({boutique.adresse})' if boutique.adresse else '')

    creneau, erreur_creneau = lire_creneau(request.form)
    if not client_nom or not client_telephone or not client_adresse or erreur_creneau:
        flash(erreur_creneau or 'Nom, téléphone et adresse sont obligatoires', 'danger')
        return render_template('client/commande.html', panier=panier, total=total, boutique=boutique,
                               client={'nom': client_nom, 'telephone': client_telephone,
                                       'adresse': '' if client_adresse.startswith('Retrait en boutique') else client_adresse},
                               zones=[z for z in boutique.zones if z.active and not z.est_retrait],
                               index_quartiers=index_quartiers([z for z in boutique.zones if z.active and not z.est_retrait]),
                               creneaux=creneaux_disponibles() + [CRENEAU_AUTRE])


    zones_actives = [z for z in boutique.zones if z.active and not z.est_retrait]
    zone = retrait or Zone.query.filter_by(id=request.form.get('zone_id', type=int), boutique_id=boutique.id, active=True).first()
    # Le quartier écrit dans l'adresse fait foi : « Agoè Télessou » est livré en zone Agoè,
    # même si une autre zone (moins chère) a été choisie dans la liste.
    promo, code_promo, remise, _ = promos.meilleure_reduction(
        boutique, client_telephone, total, request.form.get('code_promo'),
        sum(int(i['quantite']) for i in panier.values()))
    zone_adresse, _ = zone_pour_adresse(client_adresse, zones_actives) if not retrait else (None, None)
    if zone_adresse:
        zone = zone_adresse
    frais = zone.frais if zone else 0
    # Position GPS gardée seulement si elle est précise (téléphone avec GPS) : une
    # localisation par réseau peut se tromper de plusieurs kilomètres.
    precision = request.form.get('precision', type=float)
    gps_fiable = precision is not None and precision <= 500
    commande = Commande(
        boutique_id=boutique.id,
        client_nom=client_nom,
        client_telephone=client_telephone,
        client_adresse=client_adresse,
        instructions=instructions or None,
        articles_json=list(panier.values()),
        total=total - remise + frais,
        code_promo=code_promo,
        remise=remise,
        statut='nouvelle',
        zone=zone,
        frais_livraison=frais,
        creneau=creneau,
        latitude=lire_coordonnee(request.form.get('latitude'), 90),
        longitude=lire_coordonnee(request.form.get('longitude'), 180),
    )
    # Commande passée depuis un live : source « Live », rattachée au live (bilan du live)
    from models import Live
    live_vu = db.session.get(Live, session.get('live_id')) if session.get('live_id') else None
    if live_vu and live_vu.boutique_id == boutique.id and live_vu.statut in ('en_direct', 'prevu', 'termine'):
        commande.source, commande.live_id = 'live', live_vu.id
    if commande.latitude is None or commande.longitude is None or not gps_fiable:
        commande.latitude = commande.longitude = None
    enregistrer_avec_numero(commande, 'numero_commande', Commande.prochain_numero)
    numero_commande = commande.numero
    notifications.envoyer_boutique(
        boutique.id, f'🛒 Nouvelle commande n°{commande.numero}',
        f'{commande.client_nom} · {msg.fcfa(commande.total)}' + (f' · {commande.zone.nom}' if commande.zone else ''),
        url_for('boutique.commande_details', commande_id=commande.id), tag=f'nouvelle-{commande.id}')
    memoriser_commande(commande)
    if promo:
        promos.consommer(promo)
        db.session.commit()

    # ==================== MESSAGE POUR LA BOUTIQUE (WhatsApp ou messagerie LivraPlus) ====================
    message = _message_commande(commande)

    numero_boutique = msg.numero_wa(boutique.whatsapp)
    whatsapp_boutique_url = f"https://wa.me/{numero_boutique}?text={quote(message)}"

    session.pop('panier', None)

    return render_template('client/confirmation.html',
                           whatsapp_boutique_url=whatsapp_boutique_url,
                           commande=commande,
                           cle_push=notifications.cles_vapid()[0],
                           boutique=boutique)

# ==================== PAGE DU LIVREUR (lien secret, sans compte) ====================

@client_bp.route('/livraison/<code>', methods=['GET', 'POST'])
def livraison(code):
    commande = Commande.query.filter_by(code_livraison=code).first()
    if not commande or not commande.livreur:
        return render_template('client/lien_invalide.html'), 404

    if request.method == 'POST' and commande.statut == 'en_livraison':
        photo = request.files.get('photo')
        url_photo = enregistrer_photo(photo, commande.boutique_id) if photo and photo.filename else None
        if not url_photo:
            flash("Prenez d'abord la photo du colis remis au client, puis touchez « Commande livrée ».", 'danger')
            return redirect(url_for('client.livraison', code=code))
        commande.photo_preuve = url_photo
        stock.changer_statut(commande, 'livree')
        db.session.commit()

    wa_merci = msg.lien_whatsapp(commande.client_telephone, msg.livree_client(commande))         if commande.statut == 'livree' else None
    return render_template('client/livraison.html', commande=commande, wa_merci=wa_merci,
                           fcfa=msg.fcfa)

# ==================== ESPACE DU LIVREUR (lien personnel, installable) ====================

def livreur_par_code(code):
    livreur = Livreur.query.filter_by(code_acces=code).first()
    if not livreur or not livreur.actif or not livreur.boutique.active:
        abort(404)
    return livreur

@client_bp.route('/l/<code>')
def espace_livreur(code):
    livreur = livreur_par_code(code)
    a_livrer = (Commande.query.filter_by(livreur_id=livreur.id, statut='en_livraison')
                .order_by(Commande.date_commande).all())
    # Courses proposées par la boutique, pas encore prises
    proposees = (Commande.query.filter(Commande.boutique_id == livreur.boutique_id, Commande.proposee_at.isnot(None),
                                       Commande.statut.in_(['confirmee', 'echec']),
                                       Commande.livreur_id.is_(None) | (Commande.statut == 'echec'))
                 .order_by(Commande.proposee_at).all())
    debut_jour = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    livrees = (Commande.query.filter(Commande.livreur_id == livreur.id, Commande.statut == 'livree',
                                     db.or_(Commande.livre_par.is_(None), Commande.livre_par != 'boutique'))
               .order_by(Commande.date_livraison.desc()).limit(50).all())
    du_jour = [c for c in livrees if c.date_livraison and c.date_livraison >= debut_jour]
    non_reglees = (Commande.query.filter(Commande.livreur_id == livreur.id, Commande.statut.in_(['livree', 'retournee']),
                                         Commande.reglee.is_(False)).all())
    a_remettre = sum(caisse.a_remettre(c) for c in non_reglees)
    mes_frais = sum(c.frais_livraison or 0 for c in non_reglees if c.garde_frais)
    frais_a_recevoir = sum(c.frais_livraison or 0 for c in Commande.query.filter(
        Commande.livreur_id == livreur.id, Commande.statut.in_(['livree', 'retournee']), Commande.frais_payes.is_(False)).all()
        if not c.garde_frais and c.livree_par_livreur)
    return render_template('client/espace_livreur.html', livreur=livreur, a_livrer=a_livrer, livrees=livrees,
                           livrees_jour=len(du_jour), encaisse_jour=sum(c.total for c in du_jour),
                           a_remettre=a_remettre, mes_frais=mes_frais, frais_a_recevoir=frais_a_recevoir,
                           garde_frais=livreur.boutique.mode_frais != 'boutique_collecte',
                           onglet=request.args.get('onglet', 'a_livrer'), fcfa=msg.fcfa, motifs=Commande.MOTIFS_ECHEC,
                           lien_arrivee=lambda c: msg.lien_whatsapp(c.client_telephone, msg.arrivee_client(c)),
                           suivi_actif=livreur.position_at and (datetime.utcnow() - livreur.position_at).total_seconds() < 120,
                           non_lus={c.id: discussions.non_lus(c.discussion, f'livreur:{livreur.id}') for c in a_livrer if c.discussion},
                           non_lus_total=sum(discussions.non_lus(d, f'livreur:{livreur.id}') for d in discussions.discussions_livreur(livreur)),
                           cle_push=notifications.cles_vapid()[0], proposees=proposees)

MOIS_NOMS = ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août',
             'septembre', 'octobre', 'novembre', 'décembre']


@client_bp.route('/l/<code>/gains')
def espace_livreur_gains(code):
    """Ce que le livreur a gagné (ses frais de livraison) : aujourd'hui, hier, semaine,
    mois, année, ou une période qu'il choisit."""
    livreur = livreur_par_code(code)
    courses = (Commande.query.filter(Commande.livreur_id == livreur.id, Commande.statut.in_(['livree', 'retournee']),
                                     Commande.date_livraison.isnot(None),
                                     db.or_(Commande.livre_par.is_(None), Commande.livre_par != 'boutique'))
               .order_by(Commande.date_livraison.desc()).all())
    maintenant = datetime.utcnow()
    jour = maintenant.replace(hour=0, minute=0, second=0, microsecond=0)

    def bilan(debut, fin):
        cs = [c for c in courses if debut <= c.date_livraison < fin]
        return {'gains': sum(c.frais_livraison or 0 for c in cs), 'courses': len(cs), 'liste': cs,
                'encaisse': sum(c.total for c in cs)}

    debut_semaine = jour - timedelta(days=jour.weekday())
    debut_mois = jour.replace(day=1)
    debut_annee = jour.replace(month=1, day=1)
    resumes = [
        ("Aujourd'hui", bilan(jour, jour + timedelta(days=1))),
        ('Hier', bilan(jour - timedelta(days=1), jour)),
        ('Cette semaine', bilan(debut_semaine, jour + timedelta(days=1))),
        ('Ce mois', bilan(debut_mois, jour + timedelta(days=1))),
        ("Cette année", bilan(debut_annee, jour + timedelta(days=1))),
        ('Depuis le début', bilan(datetime(2000, 1, 1), jour + timedelta(days=1))),
    ]

    # Période choisie (par défaut : ce mois)
    def lire_jour(valeur, defaut):
        try:
            return datetime.strptime(valeur, '%Y-%m-%d')
        except (TypeError, ValueError):
            return defaut
    du = lire_jour(request.args.get('du'), debut_mois)
    au = lire_jour(request.args.get('au'), jour)
    if au < du:
        du, au = au, du
    periode = bilan(du, au + timedelta(days=1))
    par_jour = {}
    for c in periode['liste']:
        cle = c.date_livraison.strftime('%Y-%m-%d')
        par_jour.setdefault(cle, {'gains': 0, 'courses': 0})
        par_jour[cle]['gains'] += c.frais_livraison or 0
        par_jour[cle]['courses'] += 1
    jours = []
    j = du
    while j <= au and len(jours) < 400:
        cle = j.strftime('%Y-%m-%d')
        jours.append({'jour': j, 'cle': j.strftime('%d/%m'), **par_jour.get(cle, {'gains': 0, 'courses': 0})})
        j += timedelta(days=1)
    meilleur = max(jours, key=lambda x: x['gains']) if jours and any(x['gains'] for x in jours) else None
    jours_travailles = sum(1 for x in jours if x['courses'])

    # Mois par mois sur l'année en cours
    annee = request.args.get('annee', type=int) or maintenant.year
    mois = []
    for m in range(1, 13):
        debut = datetime(annee, m, 1)
        fin = datetime(annee + (m == 12), (m % 12) + 1, 1)
        b = bilan(debut, fin)
        mois.append({'nom': MOIS_NOMS[m - 1], 'gains': b['gains'], 'courses': b['courses']})
    annees = sorted({c.date_livraison.year for c in courses} | {maintenant.year}, reverse=True)

    garde_frais = livreur.boutique.mode_frais != 'boutique_collecte'
    a_recevoir = sum(c.frais_livraison or 0 for c in courses if not c.garde_frais and not c.frais_payes)
    return render_template('client/livreur_gains.html', livreur=livreur, resumes=resumes, periode=periode,
                           du=du, au=au, jours=jours, meilleur=meilleur, jours_travailles=jours_travailles,
                           mois=mois, annee=annee, annees=annees, garde_frais=garde_frais, a_recevoir=a_recevoir,
                           fcfa=msg.fcfa)


@client_bp.route('/l/<code>/livree/<int:commande_id>', methods=['POST'])
def espace_livreur_livree(code, commande_id):
    livreur = livreur_par_code(code)
    commande = Commande.query.filter_by(id=commande_id, livreur_id=livreur.id).first_or_404()
    if commande.statut == 'en_livraison':
        photo = request.files.get('photo')
        url_photo = enregistrer_photo(photo, commande.boutique_id) if photo and photo.filename else None
        if not url_photo:
            flash(f"Prenez d'abord la photo du colis remis au client (commande n°{commande.numero}), puis touchez « Livrée ».", 'danger')
            return redirect(url_for('client.espace_livreur', code=code))
        commande.photo_preuve = url_photo
        stock.changer_statut(commande, 'livree')
        db.session.commit()
        flash(f"Commande n°{commande.numero} livrée à {commande.date_livraison.strftime('%H:%M')}"
              + (" avec photo de preuve" if commande.photo_preuve else "") + ". Merci !", 'success')
    return redirect(url_for('client.espace_livreur', code=code))

@client_bp.route('/l/<code>/arrive/<int:commande_id>', methods=['POST'])
def espace_livreur_arrive(code, commande_id):
    """« Je suis arrivé » : heure enregistrée, téléphone du client qui sonne
    (notification), et le livreur peut aussi envoyer le message WhatsApp."""
    livreur = livreur_par_code(code)
    commande = Commande.query.filter_by(id=commande_id, livreur_id=livreur.id).first_or_404()
    prevenus = 0
    if commande.statut == 'en_livraison':
        commande.date_arrivee = datetime.utcnow()
        db.session.commit()
        prevenus = notifications.envoyer(
            commande, f'🛵 Votre livreur est arrivé !',
            f'{livreur.nom} est devant chez vous avec la commande n°{commande.numero} de '
            f'{commande.boutique.nom_boutique}. À payer : {msg.fcfa(commande.total)}.',
            url_for('client.suivi', code=commande.code_suivi))
    if request.accept_mimetypes.best == 'application/json' or request.is_json:
        return jsonify(ok=commande.statut == 'en_livraison', prevenus=prevenus,
                       heure=commande.date_arrivee.strftime('%H:%M') if commande.date_arrivee else None)
    if commande.date_arrivee:
        flash(f"Arrivée signalée à {commande.date_arrivee.strftime('%H:%M')}"
              + (" : le téléphone du client sonne." if prevenus else ". Envoyez aussi le message WhatsApp au client."), 'success')
    return redirect(url_for('client.espace_livreur', code=code))

@client_bp.route('/l/<code>/position', methods=['POST'])
def espace_livreur_position(code):
    """Position GPS envoyée par le téléphone du livreur pendant ses courses."""
    livreur = livreur_par_code(code)
    actif, message = suivi_gps.enregistrer(livreur, request.get_json(silent=True) or {})
    return jsonify(actif=actif, message=message)

@client_bp.route('/m/<cle>')
def media_message(cle):
    """Photo ou message vocal d'une discussion (lien secret)."""
    from models import MediaMessage
    m = MediaMessage.query.filter_by(cle=cle).first_or_404()
    reponse = Response(m.donnees, mimetype=m.mime)
    reponse.headers['Cache-Control'] = 'private, max-age=31536000, immutable'
    return reponse


def _api_discussion(d, qui, nom):
    if request.method == 'POST':
        message, erreur = discussions.poster(d, qui, nom, request.form, request.files)
        if erreur:
            return jsonify(ok=False, erreur=erreur), 400
        return jsonify(ok=True, message=discussions.en_dict(message, qui, discussions.lectures(d)))
    liste = discussions.messages(d, qui, request.args.get('apres', 0, type=int))
    discussions.marquer_lu(d, qui)
    autres = [n for q, n in discussions.lectures(d).items() if q != qui]
    return jsonify(messages=liste, lu_jusqu_a=max(autres) if autres else 0)


def _discussion_du_livreur(livreur, discussion_id):
    from models import Discussion
    d = db.session.get(Discussion, discussion_id)
    if not d or not discussions.peut_lire(d, f'livreur:{livreur.id}', livreur):
        abort(404)
    return d


@client_bp.route('/l/<code>/discussions')
def discussions_livreur(code):
    livreur = livreur_par_code(code)
    qui = f'livreur:{livreur.id}'
    lignes = []
    for d in discussions.discussions_livreur(livreur):
        dernier = discussions.dernier_message(d)
        lignes.append({'d': d, 'dernier': dernier, 'apercu': discussions.apercu(dernier) if dernier else '',
                       'non_lus': discussions.non_lus(d, qui)})
    return render_template('client/discussions_livreur.html', livreur=livreur, lignes=lignes)


@client_bp.route('/l/<code>/discussions/<int:discussion_id>')
def discussion_livreur(code, discussion_id):
    livreur = livreur_par_code(code)
    d = _discussion_du_livreur(livreur, discussion_id)
    c = d.commande
    return render_template('discussion.html',
                           titre=f'Commande n°{c.numero} · {c.client_nom}' if c else (
                               f'🔒 {livreur.boutique.nom_boutique} (privé)' if d.est_privee else f'👥 {livreur.boutique.nom_boutique} · tous les livreurs'),
                           sous_titre=(c.client_adresse if c else 'Seuls vous et la boutique voyez cette discussion' if d.est_privee
                                       else 'La boutique et tous les livreurs voient ces messages'),
                           secours_wa=msg.lien_whatsapp(c.client_telephone, f'Bonjour {c.client_nom}, je suis votre livreur ({livreur.boutique.nom_boutique}).') if c else None,
                           retour=url_for('client.discussions_livreur', code=code), retour_libelle='Mes discussions',
                           url_messages=url_for('client.api_discussion_livreur', code=code, discussion_id=d.id),
                           url_envoyer=url_for('client.api_discussion_livreur', code=code, discussion_id=d.id),
                           rapides=discussions.MESSAGES_RAPIDES['livreur'] if c else ['Bonjour 👋', 'Je suis disponible pour une course',
                                                                                       'Je passe faire mon versement'])


@client_bp.route('/l/<code>/api/discussions/<int:discussion_id>/messages', methods=['GET', 'POST'])
def api_discussion_livreur(code, discussion_id):
    livreur = livreur_par_code(code)
    d = _discussion_du_livreur(livreur, discussion_id)
    return _api_discussion(d, f'livreur:{livreur.id}', livreur.nom)


@client_bp.route('/l/<code>/commande/<int:commande_id>/discussion')
def discussion_commande_livreur(code, commande_id):
    livreur = livreur_par_code(code)
    commande = Commande.query.filter_by(id=commande_id, livreur_id=livreur.id).first_or_404()
    return redirect(url_for('client.discussion_livreur', code=code, discussion_id=discussions.discussion_commande(commande).id))


@client_bp.route('/l/<code>/api/non-lus')
def non_lus_livreur(code):
    livreur = livreur_par_code(code)
    qui = f'livreur:{livreur.id}'
    proposees = Commande.query.filter(Commande.boutique_id == livreur.boutique_id, Commande.proposee_at.isnot(None),
                                      Commande.statut.in_(['confirmee', 'echec'])).count()
    return jsonify(non_lus=sum(discussions.non_lus(d, qui) for d in discussions.discussions_livreur(livreur)),
                   courses=Commande.query.filter_by(livreur_id=livreur.id, statut='en_livraison').count() + proposees)

@client_bp.route('/l/<code>/alertes/abonner', methods=['POST'])
def alertes_livreur(code):
    livreur = livreur_par_code(code)
    ok = notifications.abonner_livreur(livreur, request.get_json(silent=True))
    return jsonify(ok=ok), (200 if ok else 400)


@client_bp.route('/suivi/<code>/discussion')
def discussion_client(code):
    commande = Commande.query.filter_by(code_suivi=code).first()
    if not commande:
        return render_template('client/lien_invalide.html'), 404
    memoriser_commande(commande)
    d = discussions.discussion_commande(commande)
    b = commande.boutique
    return render_template('discussion.html', boutique=b,
                           titre=f'Commande n°{commande.numero}',
                           sous_titre=f'{b.nom_boutique}' + (f' et votre livreur {commande.livreur.nom}' if commande.livreur else ''),
                           secours_wa=msg.lien_whatsapp(b.whatsapp, f'Bonjour, je vous ai écrit au sujet de ma commande n°{commande.numero}.') if b.whatsapp else None,
                           retour=url_for('client.suivi', code=code), retour_libelle='Suivi de ma commande',
                           url_messages=url_for('client.api_discussion_client', code=code),
                           url_envoyer=url_for('client.api_discussion_client', code=code),
                           rapides=discussions.MESSAGES_RAPIDES['client'],
                           aide='Posez vos questions à la boutique et au livreur : texte, photo ou message vocal.')


@client_bp.route('/suivi/<code>/envoyer-commande', methods=['POST'])
def envoyer_commande_messagerie(code):
    """Le client envoie sa commande à la boutique par la messagerie LivraPlus."""
    commande = Commande.query.filter_by(code_suivi=code).first_or_404()
    d = discussions.discussion_commande(commande)
    deja = discussions.Message.query.filter(discussions.Message.discussion_id == d.id, discussions.Message.auteur == 'client',
                                            discussions.Message.texte.like('🆕%')).first()
    if not deja:
        discussions.poster(d, 'client', commande.client_nom, {'type': 'texte', 'texte': _message_commande(commande).replace('*', '')}, {})
    memoriser_commande(commande)
    return redirect(url_for('client.discussion_client', code=code))

@client_bp.route('/suivi/<code>/api/messages', methods=['GET', 'POST'])
def api_discussion_client(code):
    commande = Commande.query.filter_by(code_suivi=code).first_or_404()
    return _api_discussion(discussions.discussion_commande(commande), 'client', commande.client_nom)


@client_bp.route('/l/<code>/disponible', methods=['POST'])
def livreur_disponible(code):
    livreur = livreur_par_code(code)
    livreur.disponible = request.form.get('disponible') == '1'
    db.session.commit()
    flash('Vous êtes disponible : les courses proposées vous arrivent.' if livreur.disponible
          else 'Vous êtes indisponible : on ne vous propose plus de courses.', 'success' if livreur.disponible else 'warning')
    return redirect(url_for('client.espace_livreur', code=code))


@client_bp.route('/l/<code>/accepter/<int:commande_id>', methods=['POST'])
def livreur_accepter(code, commande_id):
    """Le premier livreur qui accepte prend la course (les autres voient qu'elle est partie)."""
    livreur = livreur_par_code(code)
    # Prise atomique : une seule ligne peut passer de « proposée, sans livreur » à « à ce livreur »
    prise = (Commande.query.filter(Commande.id == commande_id, Commande.boutique_id == livreur.boutique_id,
                                   Commande.livreur_id.is_(None) | (Commande.statut == 'echec'),
                                   Commande.proposee_at.isnot(None), Commande.statut.in_(['confirmee', 'echec']))
             .update({Commande.livreur_id: livreur.id, Commande.proposee_at: None}, synchronize_session=False))
    if not prise:
        db.session.rollback()
        flash('Trop tard : cette course a déjà été prise par un autre livreur (ou retirée).', 'warning')
        return redirect(url_for('client.espace_livreur', code=code))
    db.session.commit()
    commande = db.session.get(Commande, commande_id)
    stock.confier(commande, livreur)
    db.session.commit()
    notifications.envoyer_boutique(livreur.boutique_id, f'✋ {livreur.nom} accepte la course n°{commande.numero}',
                                   f'Il passe récupérer la commande de {commande.client_nom}.',
                                   url_for('boutique.commande_details', commande_id=commande.id), tag=f'acceptee-{commande.id}')
    discussions.poster(discussions.discussion_commande(commande), f'livreur:{livreur.id}', livreur.nom,
                       {'type': 'texte', 'texte': f"✋ J'accepte la course n°{commande.numero}. Je passe la récupérer à la boutique."}, {})
    flash(f'Course n°{commande.numero} acceptée : passez la récupérer à la boutique'
          + (f' ({livreur.boutique.adresse})' if livreur.boutique.adresse else '') + '.', 'success')
    return redirect(url_for('client.espace_livreur', code=code))


@client_bp.route('/l/<code>/manifest.json')
def manifest_livreur(code):
    """Manifeste propre au livreur : l'application installée s'ouvre sur SON espace."""
    livreur = livreur_par_code(code)
    return jsonify({
        'name': f'LivraPlus Livreur · {livreur.boutique.nom_boutique}',
        'short_name': 'Mes livraisons',
        'id': f'/l/{code}',
        'start_url': f'/l/{code}',
        'scope': '/',
        'display': 'standalone',
        'background_color': '#0b1d35',
        'theme_color': '#0b1d35',
        'lang': 'fr',
        'icons': [
            {'src': '/static/icons/icon-192.png', 'sizes': '192x192', 'type': 'image/png', 'purpose': 'any maskable'},
            {'src': '/static/icons/icon-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any maskable'},
        ],
    })

# ==================== SUIVI DE COMMANDE (client) ====================

@client_bp.route('/suivi/<code>')
def suivi(code):
    commande = Commande.query.filter_by(code_suivi=code).first()
    if not commande:
        return render_template('client/lien_invalide.html'), 404
    memoriser_commande(commande)
    cle_push = notifications.cles_vapid()[0] if commande.statut in ('nouvelle', 'confirmee', 'en_livraison') else None
    cle_nouveautes = notifications.cles_vapid()[0]
    import confiance
    from models import Avis
    return render_template('client/suivi.html', commande=commande, boutique=commande.boutique, fcfa=msg.fcfa,
                           avis_possible=confiance.avis_possible(commande), mon_avis=Avis.query.filter_by(commande_id=commande.id).first(),
                           messages_non_lus=discussions.non_lus(commande.discussion, 'client') if commande.discussion else 0,
                           cle_push=cle_push, cle_nouveautes=cle_nouveautes, position=suivi_gps.situation(commande))

@client_bp.route('/suivi/<code>/avis', methods=['POST'])
def suivi_avis(code):
    """Le client note la boutique (1 à 5 étoiles) après la livraison."""
    import confiance
    commande = Commande.query.filter_by(code_suivi=code).first_or_404()
    _, erreur = confiance.laisser_avis(commande, request.form.get('note'), request.form.get('texte'))
    flash(erreur or 'Merci pour votre avis !', 'danger' if erreur else 'success')
    return redirect(url_for('client.suivi', code=code))

@client_bp.route('/suivi/<code>/etat')
def suivi_etat(code):
    """Interrogé régulièrement par la page de suivi ouverte (pour sonner à l'arrivée)."""
    commande = Commande.query.filter_by(code_suivi=code).first_or_404()
    return jsonify(statut=commande.statut,
                   arrivee=commande.date_arrivee.strftime('%H:%M') if commande.date_arrivee and commande.statut == 'en_livraison' else None,
                   livreur=suivi_gps.situation(commande),
                   messages_non_lus=discussions.non_lus(commande.discussion, 'client') if commande.discussion else 0)

@client_bp.route('/suivi/<code>/ma-position', methods=['POST'])
def suivi_ma_position(code):
    """Le client partage sa position : distance et heure d'arrivée précises."""
    commande = Commande.query.filter_by(code_suivi=code).first_or_404()
    d = request.get_json(silent=True) or {}
    try:
        lat, lng, precision = float(d.get('lat')), float(d.get('lng')), float(d.get('precision') or 0)
    except (TypeError, ValueError):
        return jsonify(ok=False), 400
    if commande.statut not in ('nouvelle', 'confirmee', 'en_livraison') or precision > 500 \
            or not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return jsonify(ok=False), 400
    commande.latitude, commande.longitude = lat, lng
    db.session.commit()
    return jsonify(ok=True)

@client_bp.route('/suivi/<code>/abonner', methods=['POST'])
def suivi_abonner(code):
    """Le client accepte d'être prévenu : son téléphone sonnera quand le livreur arrive."""
    commande = Commande.query.filter_by(code_suivi=code).first_or_404()
    if commande.statut not in ('nouvelle', 'confirmee', 'en_livraison'):
        return jsonify(ok=False), 400
    return jsonify(ok=notifications.abonner(commande, request.get_json(silent=True)))

@client_bp.route('/suivi/<code>/manifest.json')
def manifest_suivi(code):
    """Ajoutée à l'écran d'accueil (iPhone), la page de suivi peut recevoir l'alerte d'arrivée."""
    commande = Commande.query.filter_by(code_suivi=code).first_or_404()
    return jsonify({
        'name': f'Ma commande · {commande.boutique.nom_boutique}', 'short_name': f'Commande {commande.numero}',
        'id': f'/suivi/{code}', 'start_url': f'/suivi/{code}', 'scope': '/', 'display': 'standalone',
        'background_color': '#ffffff', 'theme_color': '#7c3aed', 'lang': 'fr',
        'icons': [{'src': '/static/icons/icon-192.png', 'sizes': '192x192', 'type': 'image/png'},
                  {'src': '/static/icons/icon-512.png', 'sizes': '512x512', 'type': 'image/png'}],
    })

# ==================== ÉCHEC DE LIVRAISON (livreur) ====================

@client_bp.route('/l/<code>/echec/<int:commande_id>', methods=['POST'])
def espace_livreur_echec(code, commande_id):
    livreur = livreur_par_code(code)
    commande = Commande.query.filter_by(id=commande_id, livreur_id=livreur.id).first_or_404()
    if commande.statut == 'en_livraison':
        motif = request.form.get('motif') if request.form.get('motif') in Commande.MOTIFS_ECHEC else 'Autre'
        note = (request.form.get('note') or '').strip()
        commande.motif_echec = (motif + (f' : {note}' if note else ''))[:200]
        commande.date_echec = datetime.utcnow()
        stock.changer_statut(commande, 'echec')
        db.session.commit()
        notifications.envoyer_boutique(
            commande.boutique_id, f'⚠️ Échec de livraison n°{commande.numero}',
            f'{livreur.nom} : {commande.motif_echec} ({commande.client_nom})',
            url_for('boutique.commande_details', commande_id=commande.id), tag=f'echec-{commande.id}')
        flash(f"Commande n°{commande.numero} signalée « {motif} ». La boutique est prévenue.", 'warning')
    return redirect(url_for('client.espace_livreur', code=code))

# ==================== CODE PROMO (vérification depuis le panier) ====================

@client_bp.route('/api/promo')
def api_promo():
    panier = session.get('panier', {})
    boutique = boutique_du_panier(panier)
    if not boutique:
        return jsonify(ok=False, message='Panier vide')
    total = sum(item['prix'] * item['quantite'] for item in panier.values())
    promo, remise, erreur = promos.verifier(boutique.id, request.args.get('code'), total,
                                          sum(int(i['quantite']) for i in panier.values()))
    if not promo:
        return jsonify(ok=False, message=erreur or 'Code invalide')
    return jsonify(ok=True, code=promo.code, remise=remise, libelle=promo.libelle,
                   message=f'Code {promo.code} appliqué : {msg.fcfa(remise)} de réduction')

# ==================== MES COMMANDES (depuis le catalogue) ====================

COOKIE_COMMANDES = 'lp_mes_commandes'


def codes_memorises():
    """Codes de suivi des commandes passées sur ce téléphone (session + cookie durable)."""
    codes = list(session.get('mes_commandes', []))
    for c in (request.cookies.get(COOKIE_COMMANDES) or '').split('.'):
        if c and c not in codes and len(c) <= 32 and c.replace('-', '').replace('_', '').isalnum():
            codes.append(c)
    return codes[:30]


def memoriser_commande(commande):
    """Ce téléphone retient ses commandes (un an) : le client les retrouve depuis le catalogue."""
    if not commande.code_suivi:
        return
    codes = [commande.code_suivi] + [c for c in codes_memorises() if c != commande.code_suivi]
    session['mes_commandes'] = codes[:30]
    session.modified = True

    @after_this_request
    def _cookie(reponse):
        reponse.set_cookie(COOKIE_COMMANDES, '.'.join(codes[:30]), max_age=365 * 24 * 3600,
                           httponly=True, samesite='Lax', secure=request.is_secure)
        return reponse


def client_connu(boutique=None):
    """Nom, téléphone et adresse de la dernière commande passée sur ce téléphone
    (pour préremplir le formulaire et les rappeler au client)."""
    codes = codes_memorises()
    if not codes:
        return {}
    q = Commande.query.filter(Commande.code_suivi.in_(codes))
    derniere = q.order_by(Commande.date_commande.desc()).first()
    if not derniere:
        return {}
    livree = q.filter(~Commande.client_adresse.like('Retrait en boutique%')).order_by(Commande.date_commande.desc()).first()
    return {'nom': derniere.client_nom, 'telephone': derniere.client_telephone,
            'adresse': livree.client_adresse if livree else ''}


def commandes_du_telephone(boutique):
    codes = codes_memorises()
    if not codes:
        return []
    return (Commande.query.filter(Commande.code_suivi.in_(codes), Commande.boutique_id == boutique.id)
            .order_by(Commande.date_commande.desc()).all())


@client_bp.route('/c/<code>/mes-commandes', methods=['GET', 'POST'])
def mes_commandes(code):
    boutique = Boutique.query.filter_by(lien_public=code).first()
    if not boutique or not boutique.active:
        return render_template('client/lien_invalide.html'), 404
    session['last_boutique_id'] = boutique.id

    if request.method == 'POST':
        # Retrouver une commande passée sur un autre téléphone : n° de commande ET téléphone
        numero = request.form.get('numero', type=int)
        tel = ''.join(ch for ch in (request.form.get('telephone') or '') if ch.isdigit())[-8:]
        trouvee = Commande.query.filter_by(boutique_id=boutique.id, numero_commande=numero).first() if numero else None
        if trouvee and len(tel) == 8 and ''.join(ch for ch in trouvee.client_telephone if ch.isdigit()).endswith(tel):
            memoriser_commande(trouvee)
            return redirect(url_for('client.suivi', code=trouvee.code_suivi))
        flash("Aucune commande ne correspond à ce numéro et ce téléphone.", 'warning')
        return redirect(url_for('client.mes_commandes', code=code))

    commandes = commandes_du_telephone(boutique)
    return render_template('client/mes_commandes.html', boutique=boutique, commandes=commandes, fcfa=msg.fcfa,
                           client=client_connu())

