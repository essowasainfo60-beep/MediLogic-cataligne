import itertools
import secrets
from urllib.parse import quote

from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash

HASH_MABOUTIK = 'maboutik-sha256$'   # mot de passe repris tel quel de Ma Boutik (converti à la 1re connexion)

db = SQLAlchemy()


def nouveau_code_lien():
    return secrets.token_urlsafe(9)  # 12 caractères aléatoires

class Boutique(UserMixin, db.Model):
    __tablename__ = 'boutiques'

    id = db.Column(db.Integer, primary_key=True)
    nom_boutique = db.Column(db.String(100), nullable=False)
    proprietaire_nom = db.Column(db.String(50), nullable=False)
    proprietaire_prenom = db.Column(db.String(50), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    mot_de_passe_hash = db.Column(db.String(200), nullable=False)
    question_secrete = db.Column(db.String(200), nullable=False)
    reponse_secrete_hash = db.Column(db.String(200), nullable=False)
    active = db.Column(db.Boolean, default=False)
    logo_url = db.Column(db.String(500), nullable=True)
    whatsapp = db.Column(db.String(50), nullable=True)  # Numéro WhatsApp de la boutique
    description = db.Column(db.Text, nullable=True)       # présentation affichée aux clients
    adresse = db.Column(db.String(255), nullable=True)    # où se trouve la boutique (point de départ des livraisons)
    latitude = db.Column(db.Float, nullable=True)         # position exacte du point de départ
    message_statut = db.Column(db.Text, nullable=True)    # message pour le statut WhatsApp (sinon message proposé)
    longitude = db.Column(db.Float, nullable=True)
    # Réduction client fidèle (voir promos.fidelite)
    fidelite_actif = db.Column(db.Boolean, nullable=False, default=False, server_default='false')
    fidelite_seuil = db.Column(db.Integer, nullable=True)          # nombre de commandes livrées
    fidelite_type = db.Column(db.String(20), nullable=True)        # 'pourcentage' ou 'montant'
    fidelite_valeur = db.Column(db.Float, nullable=True)
    fidelite_mode = db.Column(db.String(20), nullable=True)        # 'toutes' ou 'palier'
    fidelite_minimum = db.Column(db.Float, nullable=True)          # achat minimum (FCFA)
    # Frais de livraison : 'livreur_garde' (il garde ses frais et ne remet que les articles)
    # ou 'boutique_collecte' (il remet tout, la boutique le paie ensuite). Voir caisse.py.
    mode_frais = db.Column(db.String(20), nullable=False, default='livreur_garde', server_default='livreur_garde')
    # Synchronisation du stock avec Ma Boutik (transition) : empreinte de la clé, dernier envoi reçu
    cle_synchro = db.Column(db.String(64), nullable=True)
    derniere_synchro = db.Column(db.DateTime, nullable=True)
    # Dernière annonce de nouveautés envoyée aux clients (au plus une par jour)
    derniere_annonce = db.Column(db.DateTime, nullable=True)
    # Déconnexion automatique après X minutes sans activité (0 = jamais)
    deconnexion_minutes = db.Column(db.Integer, nullable=False, default=15, server_default='15')
    date_inscription = db.Column(db.DateTime, default=datetime.utcnow)
    # Abonnement mensuel (fixé par l'administrateur, voir abonnement.py)
    abonnement_prix = db.Column(db.Float, nullable=True)          # FCFA par mois ; vide ou 0 = gratuit
    abonnement_debut = db.Column(db.String(7), nullable=True)     # premier mois facturé, 'AAAA-MM'
    # Espace Mixx by Yas / Moov Money (Flooz) : voir momo.py
    momo_caisse = db.Column(db.String(10), nullable=True)          # 'separee' (défaut) ou 'boutique'
    modules = db.Column(db.JSON, nullable=True)                    # {'catalogue': bool, 'commandes'…} ; vide = tout (modules_boutique.py)
    # Confiance et sécurité (moderation.py)
    regles_version = db.Column(db.Integer, nullable=True)          # version des règles acceptée
    regles_acceptees_le = db.Column(db.DateTime, nullable=True)
    certification = db.Column(db.String(10), nullable=True)        # None = automatique, 'oui' accordée, 'non' retirée
    spectateurs_bloques = db.Column(db.JSON, nullable=True)        # clés des spectateurs bloqués dans ses lives
    identite_verifiee = db.Column(db.Boolean, nullable=False, default=False, server_default='false')
    momo_seuil = db.Column(db.Integer, nullable=True)              # alerte « solde bas » (FCFA)
    momo_grilles = db.Column(db.JSON, nullable=True)               # {'mixx': [[max, frais], …], 'flooz': […]}
    momo_reglages = db.Column(db.JSON, nullable=True)              # {'marchand': {'mixx': bool…}, 'annulation_max': {'mixx': F…}}
    formule = db.Column(db.String(20), nullable=True)             # code d'une Formule (demarrage, pro, premium…)
    essai_fin = db.Column(db.Date, nullable=True)                 # formule Démarrage : dernier jour de l'essai gratuit
    derniere_activite = db.Column(db.DateTime, nullable=True)     # dernière utilisation de l'espace boutique
    # Code secret du lien envoyé aux clients (/c/<code>) : impossible à deviner,
    # contrairement à /boutique/1, /boutique/2… Régénérable pour couper l'ancien lien.
    lien_public = db.Column(db.String(32), unique=True, index=True, default=lambda: nouveau_code_lien())

    def set_mot_de_passe(self, mot_de_passe):
        self.mot_de_passe_hash = generate_password_hash(mot_de_passe)

    def verifier_mot_de_passe(self, mot_de_passe):
        return check_password_hash(self.mot_de_passe_hash, mot_de_passe)

    def set_reponse_secrete(self, reponse):
        self.reponse_secrete_hash = generate_password_hash(reponse.lower().strip())

    def verifier_reponse_secrete(self, reponse):
        return check_password_hash(self.reponse_secrete_hash, reponse.lower().strip())

    @property
    def lien_carte(self):
        if self.latitude is not None and self.longitude is not None:
            return f'https://www.google.com/maps/search/?api=1&query={self.latitude},{self.longitude}'
        return f'https://www.google.com/maps/search/?api=1&query={quote(self.adresse)}' if self.adresse else None

    @property
    def lien_itineraire(self):
        """Itinéraire Google Maps jusqu'à la boutique (pour venir récupérer sa commande)."""
        if self.latitude is not None and self.longitude is not None:
            return f'https://www.google.com/maps/dir/?api=1&destination={self.latitude},{self.longitude}'
        return f'https://www.google.com/maps/dir/?api=1&destination={quote(self.adresse)}' if self.adresse else None

    @property
    def zone_retrait(self):
        """Zone « Retrait en boutique » (le client vient chercher sa commande), si elle est active."""
        return next((z for z in self.zones if z.active and z.est_retrait), None)

    est_vendeur = False
    role = 'gerant'
    role_libelle = 'Gérant·e'

    @property
    def nom_utilisateur(self):
        return f'{self.proprietaire_prenom} {self.proprietaire_nom} (gérant)'

    def get_id(self):
        return str(self.id)

class Vendeur(UserMixin, db.Model):
    __tablename__ = 'vendeurs'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False)
    nom = db.Column(db.String(50), nullable=False)
    prenom = db.Column(db.String(50), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    mot_de_passe_hash = db.Column(db.String(200), nullable=False)
    actif = db.Column(db.Boolean, default=True)
    date_creation = db.Column(db.DateTime, default=datetime.utcnow)
    role = db.Column(db.String(20), nullable=False, default='vendeur', server_default='vendeur')
    derniere_activite = db.Column(db.DateTime, nullable=True)

    boutique = db.relationship('Boutique', backref=db.backref('vendeurs', cascade='all, delete-orphan'))

    ROLES = {
        'vendeur': ('Vendeur', 'Commandes, clients, impression'),
        'caissier': ('Caissier', 'Comme vendeur + la caisse'),
        'gestionnaire': ('Gestionnaire', 'Tout sauf le compte du gérant'),
    }

    @property
    def role_libelle(self):
        return self.ROLES.get(self.role, (self.role, ''))[0]

    def set_mot_de_passe(self, mot_de_passe):
        self.mot_de_passe_hash = generate_password_hash(mot_de_passe)

    def verifier_mot_de_passe(self, mot_de_passe):
        h = self.mot_de_passe_hash or ''
        if h.startswith(HASH_MABOUTIK):
            # Compte repris de Ma Boutik : même mot de passe qu'avant (SHA-256 de Ma Boutik) ;
            # au premier passage réussi, il est converti au format sûr de LivraPlus.
            import hashlib
            import hmac
            if not hmac.compare_digest(h[len(HASH_MABOUTIK):], hashlib.sha256((mot_de_passe or '').encode()).hexdigest()):
                return False
            self.set_mot_de_passe(mot_de_passe)
            return True
        return check_password_hash(h, mot_de_passe)

    def get_id(self):
        return f"vendeur_{self.id}"


class EspaceVendeur(UserMixin):
    """Utilisateur connecté en tant que vendeur : il travaille sur les données de
    SA boutique (current_user.id = id de la boutique), avec un rôle limité
    (voir boutique_routes.PERMISSIONS)."""
    est_vendeur = True

    def __init__(self, vendeur):
        self.vendeur = vendeur

    def __getattr__(self, nom):          # tout le reste vient de la boutique
        return getattr(self.vendeur.boutique, nom)

    def get_id(self):
        return f'vendeur_{self.vendeur.id}'

    @property
    def id(self):
        return self.vendeur.boutique_id

    @property
    def role(self):
        return self.vendeur.role

    @property
    def role_libelle(self):
        return self.vendeur.role_libelle

    @property
    def proprietaire_prenom(self):
        return self.vendeur.prenom

    @property
    def proprietaire_nom(self):
        return self.vendeur.nom

    @property
    def email(self):
        return self.vendeur.email

    @property
    def nom_utilisateur(self):
        return f'{self.vendeur.prenom} {self.vendeur.nom} ({self.vendeur.role_libelle.lower()})'

    def verifier_mot_de_passe(self, mot_de_passe):
        return self.vendeur.verifier_mot_de_passe(mot_de_passe)

    def set_mot_de_passe(self, mot_de_passe):
        self.vendeur.set_mot_de_passe(mot_de_passe)

class Article(db.Model):
    __tablename__ = 'articles'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False)
    nom = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text)
    prix = db.Column(db.Float, nullable=False)
    photos_urls = db.Column(db.JSON, default=list)
    stock = db.Column(db.Integer, nullable=True)  # None = stock non suivi pour cet article
    numero = db.Column(db.Integer, nullable=True)  # n° propre à la boutique : 1, 2, 3…
    # Choix proposés au client, ex. {"Pointure": ["24", "25"], "Couleur": ["Vert", "Noir"]}
    options = db.Column(db.JSON, nullable=True)
    # Variantes = chaque combinaison des choix, avec son stock (et son prix s'il diffère) :
    #   {"Couleur=Vert|Pointure=24": {"stock": 2, "prix": null}, …}
    variantes = db.Column(db.JSON, nullable=True)
    # Vrai = le stock est compté variante par variante (le stock de l'article est alors leur somme)
    stock_par_variante = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    # Annonce aux clients abonnés : 'en_attente' (partira à la prochaine annonce), 'annoncee', ou vide
    annonce = db.Column(db.String(12), nullable=True)
    # Courte vidéo de présentation (/video/<id>), stockée dans la base comme les photos
    video_url = db.Column(db.String(50), nullable=True)
    # Vente au comptoir : code-barres (EAN, Code 128… ; les variantes peuvent avoir le leur : variantes[clé]['cb'])
    code_barre = db.Column(db.String(40), nullable=True, index=True)
    # Prix d'achat (pour le bénéfice) ; facultatif
    prix_achat = db.Column(db.Float, nullable=True)
    # Catégorie (Sacs, Parfums, Robes…) : pour retrouver vite l'article à la caisse
    categorie = db.Column(db.String(60), nullable=True)
    # Affiché dans le catalogue en ligne ? (sinon : vendu seulement au comptoir / par la boutique)
    en_ligne = db.Column(db.Boolean, nullable=False, default=True, server_default='1')
    # Photo à montrer quand le client choisit une valeur : {"Couleur": {"Noir": "<url de la photo>"}}
    photos_choix = db.Column(db.JSON, nullable=True)

    # ---------- Variantes ----------
    @staticmethod
    def cle_de(choisis):
        """Clé d'une variante, indépendante de l'ordre des choix : « Couleur=Vert|Pointure=24 »."""
        return '|'.join(f'{o}={choisis[o]}' for o in sorted(choisis))

    @staticmethod
    def choix_de_cle(cle):
        return dict(p.split('=', 1) for p in (cle or '').split('|') if '=' in p)

    def libelle_choix(self, choisis):
        """« Pointure 24, Vert » (dans l'ordre des choix de l'article)."""
        morceaux = []
        for option in (self.options or {}):
            valeur = choisis.get(option, '')
            nom = option.lower()
            morceaux.append(f'{option} {valeur}' if nom.startswith(('taille', 'pointure', 'contenance', 'mémoire', 'memoire'))
                            else valeur)
        return ', '.join(morceaux)

    def libelle_cle(self, cle):
        return self.libelle_choix(self.choix_de_cle(cle))

    def combinaisons(self):
        """Toutes les variantes possibles : [(clé, {option: valeur}), …] dans l'ordre des choix."""
        options = self.options or {}
        if not options:
            return []
        noms = list(options)
        resultat = []
        for valeurs in itertools.product(*(options[n] for n in noms)):
            choisis = dict(zip(noms, valeurs))
            resultat.append((self.cle_de(choisis), choisis))
        return resultat

    @property
    def suit_variantes(self):
        """Le stock est-il suivi variante par variante ?"""
        return bool(self.options) and bool(self.stock_par_variante)

    def variante(self, cle):
        return (self.variantes or {}).get(cle) or {}

    def stock_variante(self, cle):
        """Stock de la variante (None si le stock n'est pas suivi par variante)."""
        if not self.suit_variantes:
            return None
        return int(self.variante(cle).get('stock') or 0)

    def prix_de(self, cle=None):
        prix = self.variante(cle).get('prix') if cle else None
        return float(prix) if prix is not None else self.prix

    @property
    def prix_min(self):
        prix = [self.prix_de(c) for c, _ in self.combinaisons()] or [self.prix]
        return min(prix)

    @property
    def prix_differents(self):
        return len({self.prix_de(c) for c, _ in self.combinaisons()}) > 1

    def lignes_variantes(self):
        """Pour l'affichage : [{cle, libelle, stock, prix}] de toutes les combinaisons."""
        return [{'cle': c, 'choix': ch, 'libelle': self.libelle_choix(ch), 'stock': self.stock_variante(c),
                 'prix': self.prix_de(c)} for c, ch in self.combinaisons()]

    @property
    def variantes_epuisees(self):
        if not self.suit_variantes:
            return 0
        return sum(1 for c, _ in self.combinaisons() if self.stock_variante(c) <= 0)

    def cle_depuis_texte(self, texte):
        """Retrouve la variante d'une ancienne ligne de commande à partir de son texte « Pointure 24, Vert »."""
        if not texte:
            return None
        for cle, choisis in self.combinaisons():
            if self.libelle_choix(choisis) == texte:
                return cle
        return None

    def recalculer_stock(self):
        if self.suit_variantes:
            self.stock = sum(self.stock_variante(c) for c, _ in self.combinaisons())

    def photos_valeurs(self):
        """{option: {valeur: index de la photo}} pour changer la photo quand le client choisit."""
        photos = [p for p in (self.photos_urls or []) if p]
        resultat = {}
        for option, valeurs in (self.photos_choix or {}).items():
            for valeur, url in (valeurs or {}).items():
                if url in photos:
                    resultat.setdefault(option, {})[valeur] = photos.index(url)
        return resultat

    def donnees_variantes(self, reserves=None):
        """Ce dont la page a besoin pour griser les variantes épuisées et changer prix / photo.
        reserves : quantités déjà commandées (commandes en cours), déduites du stock."""
        v = {}
        for cle, _ in self.combinaisons():
            e = {}
            if self.suit_variantes:
                e['s'] = self.stock_variante(cle) - (reserves or {}).get((self.id, cle), 0)
            prix = self.variante(cle).get('prix')
            if prix is not None:
                e['p'] = float(prix)
            v[cle] = e
        return {'options': self.options or {}, 'suivi': self.suit_variantes, 'prix': self.prix, 'v': v,
                'photos': self.photos_valeurs()}

    def choisir(self, choisis):
        """Valide les choix ({option: valeur}) ; renvoie (texte « Pointure 24, Vert », clé) ou lève ValueError."""
        propres = {}
        for option, valeurs in (self.options or {}).items():
            valeur = (choisis.get(option) or '').strip()
            if valeur not in valeurs:
                raise ValueError(f'Choisissez : {option.lower()}')
            propres[option] = valeur
        if not propres:
            return '', None
        return self.libelle_choix(propres), self.cle_de(propres)

    def lire_choix(self, choisis):
        """Valide les choix du client ({option: valeur}) ; renvoie le texte « Taille M, Rouge » ou lève ValueError."""
        return self.choisir(choisis)[0]

    @staticmethod
    def prochain_numero(boutique_id):
        dernier = db.session.query(db.func.max(Article.numero)).filter(Article.boutique_id == boutique_id).scalar()
        return (dernier or 0) + 1
    archive = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    boutique = db.relationship('Boutique', backref=db.backref('articles', cascade='all, delete-orphan'))

class Commande(db.Model):
    __tablename__ = 'commandes'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False)
    client_nom = db.Column(db.String(100), nullable=False)
    client_telephone = db.Column(db.String(50), nullable=False)
    client_adresse = db.Column(db.Text, nullable=False)
    instructions = db.Column(db.Text, nullable=True)
    articles_json = db.Column(db.JSON, nullable=False)
    total = db.Column(db.Float, nullable=False)
    numero_commande = db.Column(db.Integer, nullable=True)
    statut = db.Column(db.String(20), nullable=False, default='nouvelle', server_default='nouvelle')
    date_commande = db.Column(db.DateTime, default=datetime.utcnow)
    lu = db.Column(db.Boolean, default=False)
    # Position GPS partagée par le client au moment de commander (facultatif)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    # Livraison
    livreur_id = db.Column(db.Integer, db.ForeignKey('livreurs.id'), nullable=True)
    code_livraison = db.Column(db.String(32), unique=True, nullable=True)  # lien secret du livreur
    date_livraison = db.Column(db.DateTime, nullable=True)
    # D'où vient la commande : catalogue en ligne, ou saisie par la boutique (live TikTok…)
    source = db.Column(db.String(30), nullable=False, default='catalogue', server_default='catalogue')
    live_id = db.Column(db.Integer, nullable=True)                 # commande passée pendant un live (lives.py)
    zone_id = db.Column(db.Integer, db.ForeignKey('zones.id'), nullable=True)
    stock_deduit = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    # total = sous-total des articles + frais de livraison (montant à encaisser)
    frais_livraison = db.Column(db.Float, nullable=False, default=0, server_default='0')
    # Caisse : l'argent de la commande a-t-il été remis à la boutique ? Les frais payés au livreur ?
    reglee = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    date_reglement = db.Column(db.DateTime, nullable=True)
    frais_payes = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    # Lien de suivi envoyé au client (/suivi/<code>)
    code_suivi = db.Column(db.String(32), unique=True, index=True, default=lambda: nouveau_code_lien())
    # Livraison ratée (client absent, injoignable…) : motif noté par le livreur
    motif_echec = db.Column(db.String(200), nullable=True)
    date_echec = db.Column(db.DateTime, nullable=True)
    tentatives = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    # Photo prise par le livreur à la remise (preuve de livraison)
    photo_preuve = db.Column(db.String(300), nullable=True)
    date_depart = db.Column(db.DateTime, nullable=True)   # remise au livreur (dernière tentative)
    date_arrivee = db.Column(db.DateTime, nullable=True)  # le livreur a signalé « Je suis arrivé »
    livre_par = db.Column(db.String(20), nullable=True)   # 'boutique' = remise par la boutique ; vide = par le livreur
    proposee_at = db.Column(db.DateTime, nullable=True)   # proposée aux livreurs disponibles (le premier qui accepte la prend)
    # Moment de livraison souhaité par le client (« Demain 05/11 · Soir (16h-20h) »)
    creneau = db.Column(db.String(80), nullable=True)
    # Qui a fait quoi (gérant ou vendeur)
    saisie_par = db.Column(db.String(120), nullable=True)
    confirmee_par = db.Column(db.String(120), nullable=True)
    # Code promo : réduction sur les articles (total = articles - remise + livraison)
    code_promo = db.Column(db.String(30), nullable=True)
    remise = db.Column(db.Float, nullable=False, default=0, server_default='0')
    # Frais de livraison de CETTE commande : 'livreur_garde' (il garde sa course, il rapporte les articles)
    # ou 'boutique_collecte' (il rapporte tout, la boutique lui paie ses frais après). Vide = réglage de la boutique.
    mode_frais = db.Column(db.String(20), nullable=True)
    # Livraison mise de côté quand le client « passe à la boutique » : {adresse, zone_id, lat, lng}
    # (remise telle quelle s'il est finalement livré)
    livraison_avant_retrait = db.Column(db.JSON, nullable=True)
    # Vente au comptoir : moyen de paiement et somme reçue (pour la monnaie rendue sur le ticket)
    mode_paiement = db.Column(db.String(20), nullable=True)
    montant_recu = db.Column(db.Float, nullable=True)
    # Vente à crédit : ce qui est déjà payé (cumul) et ce que le client doit encore (créance)
    montant_paye = db.Column(db.Float, nullable=True)
    reste_du = db.Column(db.Float, nullable=False, default=0, server_default='0')

    boutique = db.relationship('Boutique', backref=db.backref('commandes', cascade='all, delete-orphan'))
    livreur = db.relationship('Livreur', backref='commandes')
    zone = db.relationship('Zone', backref='commandes')

    STATUTS = {
        'nouvelle': ('Nouvelle', 'bg-blue-100 text-blue-800'),
        'confirmee': ('Confirmée · à livrer', 'bg-yellow-100 text-yellow-800'),
        'en_livraison': ('En livraison', 'bg-purple-100 text-purple-800'),
        'echec': ('Échec · à relancer', 'bg-red-100 text-red-800'),
        'livree': ('Livrée', 'bg-green-100 text-green-800'),
        'retournee': ('Retournée', 'bg-orange-100 text-orange-800'),
        'annulee': ('Annulée', 'bg-red-100 text-red-800'),
    }

    MOTIFS_ECHEC = ['Client injoignable', 'Client absent', 'Refus du client', 'Adresse introuvable',
                    'Reporté à la demande du client', 'Problème de paiement', 'Autre']

    SOURCES = {
        'catalogue': 'Catalogue en ligne',
        'tiktok': 'Live TikTok',
        'facebook': 'Facebook',
        'instagram': 'Instagram',
        'whatsapp': 'WhatsApp',
        'telephone': 'Appel téléphonique',
        'boutique': 'En boutique',
        'comptoir': 'Vente au comptoir',
        'live': 'Live (LivraLive)',
        'autre': 'Autre',
    }

    @property
    def source_libelle(self):
        return self.SOURCES.get(self.source, self.source)

    @staticmethod
    def prochain_numero(boutique_id):
        """Numéro propre à la boutique : 1, 2, 3… (max + 1, sûr même après suppression)."""
        dernier = db.session.query(db.func.max(Commande.numero_commande)).filter(
            Commande.boutique_id == boutique_id).scalar()
        return (dernier or 0) + 1

    @property
    def zone_suggeree(self):
        """Zone que l'adresse désigne, si elle diffère de la zone enregistrée (sinon None)."""
        from zones_detection import zone_pour_adresse
        zones = [z for z in self.boutique.zones if z.active]
        trouvee, _ = zone_pour_adresse(self.client_adresse, zones)
        return trouvee if trouvee and trouvee.id != self.zone_id else None

    @property
    def sous_total(self):
        return sum(a['prix'] * a['quantite'] for a in self.articles_json)

    @property
    def articles_texte(self):
        """« Robe (Noir) x2, Sac x1 » : les articles sur une ligne (historique, caisse, export)."""
        return ', '.join(f"{a['nom']} x{a['quantite']}" for a in self.articles_json or [])

    @property
    def net_articles(self):
        """Ce que rapportent les articles à la boutique, après la remise."""
        return self.sous_total - (self.remise or 0)

    def recalculer_total(self):
        self.total = self.net_articles + (self.frais_livraison or 0)

    @property
    def numero(self):
        return self.numero_commande

    @property
    def lien_carte(self):
        """Itinéraire Google Maps vers le client (position GPS sinon adresse)."""
        if self.latitude is not None and self.longitude is not None:
            destination = f"{self.latitude},{self.longitude}"
        else:
            destination = quote(self.client_adresse or '')
        return f"https://www.google.com/maps/dir/?api=1&destination={destination}"

    @property
    def carte_integree(self):
        """Carte OpenStreetMap à intégrer (seulement si la position GPS est connue)."""
        if self.latitude is None or self.longitude is None:
            return None
        lat, lon, d = self.latitude, self.longitude, 0.004
        return (f"https://www.openstreetmap.org/export/embed.html?bbox={lon-d},{lat-d},{lon+d},{lat+d}"
                f"&layer=mapnik&marker={lat},{lon}")

    @property
    def libelle_remise(self):
        return 'Réduction client fidèle' if self.code_promo == 'FIDELITE' else f'Code {self.code_promo}'

    @property
    def statut_libelle(self):
        if self.est_retrait:
            return {'confirmee': 'Confirmée · à retirer', 'livree': 'Remise au client'}.get(
                self.statut, self.STATUTS.get(self.statut, (self.statut, ''))[0])
        return self.STATUTS.get(self.statut, (self.statut, ''))[0]

    @property
    def est_payee(self):
        """Le client a payé : la commande lui a été livrée ou remise."""
        return self.statut in ('livree', 'retournee')

    @property
    def garde_frais(self):
        """Le livreur garde-t-il ses frais de livraison sur cette commande ?"""
        return (self.mode_frais or self.boutique.mode_frais) != 'boutique_collecte'

    @property
    def frais_a_payer_livreur(self):
        """Frais encore dus au livreur (il a tout rapporté, la boutique ne l'a pas encore payé)."""
        if self.statut not in ('livree', 'retournee') or not self.livree_par_livreur or self.garde_frais or self.frais_payes:
            return 0
        return self.frais_livraison or 0

    @property
    def livree_par_livreur(self):
        """Livrée (ou en cours) par le livreur : c'est lui qui encaisse et remet l'argent."""
        return bool(self.livreur_id) and self.livre_par != 'boutique'

    @property
    def livre_par_nom(self):
        """Qui a remis la commande au client : le nom du livreur, ou « Boutique »."""
        return self.livreur.nom if self.livree_par_livreur and self.livreur else 'Boutique'

    @property
    def est_retrait(self):
        """Le client passe lui-même récupérer sa commande à la boutique (pas de livraison)."""
        return bool(self.zone and self.zone.est_retrait)

    @property
    def statut_classe(self):
        return self.STATUTS.get(self.statut, ('', 'bg-gray-100 text-gray-800'))[1]


def enregistrer_avec_numero(objet, champ, prochain, essais=5):
    """Ajoute `objet` avec le prochain numéro de sa boutique. Si deux enregistrements
    simultanés prennent le même numéro, l'index unique refuse le second : on réessaie."""
    from sqlalchemy.exc import IntegrityError
    for essai in range(essais):
        with db.session.no_autoflush:
            setattr(objet, champ, prochain(objet.boutique_id))
        db.session.add(objet)
        try:
            db.session.commit()
            return objet
        except IntegrityError:
            db.session.rollback()
            if essai == essais - 1:
                raise


class Photo(db.Model):
    """Image (photo d'article ou logo) stockée directement dans la base Neon."""
    __tablename__ = 'photos'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    donnees = db.Column(db.LargeBinary, nullable=False)
    mime = db.Column(db.String(50), nullable=False, default='image/jpeg')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    boutique = db.relationship('Boutique', backref=db.backref('photos', cascade='all, delete-orphan', lazy='dynamic'))


class Video(db.Model):
    """Courte vidéo d'article stockée dans la base (recompressée en MP4 720p quand ffmpeg est là)."""
    __tablename__ = 'videos'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    article_id = db.Column(db.Integer, db.ForeignKey('articles.id', ondelete='SET NULL'), nullable=True, index=True)
    publication_id = db.Column(db.Integer, nullable=True, index=True)   # vidéo d'une publication LivraLive
    donnees = db.Column(db.LargeBinary, nullable=False)
    mime = db.Column(db.String(50), nullable=False, default='video/mp4')
    taille = db.Column(db.Integer, nullable=False, default=0)
    duree = db.Column(db.Integer, nullable=True)                     # secondes
    statut = db.Column(db.String(15), nullable=False, default='prete')   # a_compresser | prete
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    boutique = db.relationship('Boutique', backref=db.backref('videos', cascade='all, delete-orphan', lazy='dynamic'))


class PaiementCreance(db.Model):
    """Remboursement (partiel ou total) d'une vente à crédit. Encaissé par un vendeur :
    en attente jusqu'à la validation du gérant / caissier (comme dans Ma Boutik)."""
    __tablename__ = 'paiements_creances'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    commande_id = db.Column(db.Integer, db.ForeignKey('commandes.id', ondelete='CASCADE'), nullable=False, index=True)
    montant = db.Column(db.Float, nullable=False)
    mode = db.Column(db.String(20), nullable=False, default='especes')
    statut = db.Column(db.String(12), nullable=False, default='valide', index=True)   # valide | en_attente | refuse
    par = db.Column(db.String(120), nullable=True)
    valide_par = db.Column(db.String(120), nullable=True)
    motif_refus = db.Column(db.String(200), nullable=True)
    date = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    date_validation = db.Column(db.DateTime, nullable=True)

    commande = db.relationship('Commande', backref=db.backref('paiements_creance', cascade='all, delete-orphan',
                                                               order_by='PaiementCreance.date'))


class DemandeGerant(db.Model):
    """Demande d'un vendeur au gérant : charge (sortie de caisse) ou annulation de vente."""
    __tablename__ = 'demandes_gerant'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    type = db.Column(db.String(20), nullable=False)                 # charge | annulation_vente
    commande_id = db.Column(db.Integer, db.ForeignKey('commandes.id', ondelete='CASCADE'), nullable=True)
    montant = db.Column(db.Float, nullable=False, default=0)
    categorie = db.Column(db.String(50), nullable=True)
    motif = db.Column(db.String(200), nullable=True)
    demandeur = db.Column(db.String(120), nullable=True)
    statut = db.Column(db.String(12), nullable=False, default='en_attente', index=True)  # en_attente | validee | refusee
    traite_par = db.Column(db.String(120), nullable=True)
    motif_refus = db.Column(db.String(200), nullable=True)
    date = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    date_traitement = db.Column(db.DateTime, nullable=True)

    commande = db.relationship('Commande')


class Approvisionnement(db.Model):
    """Bon de réception de marchandise : fournisseur, lignes (article, variante, quantité, prix d'achat)."""
    __tablename__ = 'approvisionnements'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    date = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    fournisseur = db.Column(db.String(120), nullable=True)
    lignes = db.Column(db.JSON, nullable=False, default=list)
    total = db.Column(db.Float, nullable=False, default=0)
    paye = db.Column(db.Boolean, nullable=False, default=True)
    date_paiement = db.Column(db.DateTime, nullable=True)
    par = db.Column(db.String(120), nullable=True)
    note = db.Column(db.String(200), nullable=True)


class SynchroMaBoutik(db.Model):
    """Mouvement de stock reçu de Ma Boutik (une référence n'est jamais appliquée deux fois)."""
    __tablename__ = 'synchro_maboutik'
    __table_args__ = (db.UniqueConstraint('boutique_id', 'ref', name='uq_synchro_ref'),)

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    ref = db.Column(db.String(80), nullable=False)
    type = db.Column(db.String(20), nullable=False)
    produit = db.Column(db.String(200), nullable=False)
    delta = db.Column(db.Integer, nullable=False, default=0)
    statut = db.Column(db.String(10), nullable=False)          # applique | inconnu
    note = db.Column(db.String(200), nullable=True)
    article_id = db.Column(db.Integer, db.ForeignKey('articles.id', ondelete='SET NULL'), nullable=True)
    date_maboutik = db.Column(db.String(20), nullable=True)
    date = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class CleBiometrique(db.Model):
    """Appareil autorisé à se connecter par Face ID / empreinte / Windows Hello
    (WebAuthn). On ne stocke que la clé publique : la biométrie reste sur l'appareil."""
    __tablename__ = 'cles_biometriques'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    credential_id = db.Column(db.String(400), unique=True, nullable=False)
    cle_publique = db.Column(db.LargeBinary, nullable=False)
    compteur = db.Column(db.Integer, default=0)
    libelle = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    derniere_utilisation = db.Column(db.DateTime)

    boutique = db.relationship('Boutique', backref=db.backref('cles_biometriques', cascade='all, delete-orphan'))


class Livreur(db.Model):
    """Livreur d'une boutique. Il n'a pas de compte : il reçoit pour chaque
    course un lien secret (/livraison/<code>) pour voir la carte et valider."""
    __tablename__ = 'livreurs'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    nom = db.Column(db.String(100), nullable=False)
    telephone = db.Column(db.String(50), nullable=False)
    actif = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # Lien secret de l'espace du livreur (/l/<code>), installable sur son téléphone
    code_acces = db.Column(db.String(32), unique=True, index=True, default=lambda: nouveau_code_lien())
    disponible = db.Column(db.Boolean, nullable=False, default=True, server_default='1')  # prêt à prendre des courses
    # Livreur externe (taxi-moto, coursier…) sans téléphone ni application : la boutique gère ses courses
    externe = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    # Dernière position GPS envoyée pendant une course (voir suivi_gps.py)
    position_lat = db.Column(db.Float, nullable=True)
    position_lng = db.Column(db.Float, nullable=True)
    position_at = db.Column(db.DateTime, nullable=True)

    boutique = db.relationship('Boutique', backref=db.backref('livreurs', cascade='all, delete-orphan'))

    @property
    def telephone_whatsapp(self):
        import messages_whatsapp
        return messages_whatsapp.numero_wa(self.telephone)


class Zone(db.Model):
    """Zone de livraison (quartiers) confiée de préférence à un livreur :
    à l'attribution d'une commande de cette zone, ce livreur est proposé d'office."""
    __tablename__ = 'zones'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    nom = db.Column(db.String(100), nullable=False)
    quartiers = db.Column(db.Text)  # quartiers couverts, pour aider le client à choisir
    livreur_id = db.Column(db.Integer, db.ForeignKey('livreurs.id'), nullable=True)
    frais = db.Column(db.Float, nullable=False, default=0, server_default='0')  # frais de livraison de la zone
    active = db.Column(db.Boolean, default=True)

    boutique = db.relationship('Boutique', backref=db.backref('zones', cascade='all, delete-orphan'))
    livreur = db.relationship('Livreur', backref='zones')

    @property
    def est_retrait(self):
        """Zone où le client vient lui-même chercher sa commande (« Retrait en boutique »)."""
        return 'retrait' in (self.nom or '').lower()


class MouvementStock(db.Model):
    """Journal de chaque entrée / sortie de stock : rien ne change sans trace."""
    __tablename__ = 'mouvements_stock'

    TYPES = {
        'entree': 'Entrée (réception)',
        'vente': 'Vente livrée',
        'annulation': 'Annulation de livraison',
        'retour': 'Retour client',
        'inventaire': 'Correction d\'inventaire',
    }

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    article_id = db.Column(db.Integer, db.ForeignKey('articles.id'), nullable=False, index=True)
    commande_id = db.Column(db.Integer, db.ForeignKey('commandes.id'), nullable=True)
    type = db.Column(db.String(20), nullable=False)
    quantite = db.Column(db.Integer, nullable=False)  # + entrée, - sortie
    stock_apres = db.Column(db.Integer, nullable=False)
    note = db.Column(db.String(255))
    # Variante concernée (« Pointure 24, Vert ») et son stock après le mouvement
    variante = db.Column(db.String(150), nullable=True)
    stock_variante_apres = db.Column(db.Integer, nullable=True)
    date = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    boutique = db.relationship('Boutique', backref=db.backref('mouvements_stock', cascade='all, delete-orphan', lazy='dynamic'))
    article = db.relationship('Article', backref=db.backref('mouvements', cascade='all, delete-orphan', lazy='dynamic'))
    commande = db.relationship('Commande', backref='mouvements_stock')

    @property
    def type_libelle(self):
        return self.TYPES.get(self.type, self.type)


class Retour(db.Model):
    """Articles rapportés après livraison : échange ou retour définitif."""
    __tablename__ = 'retours'

    id = db.Column(db.Integer, primary_key=True)
    commande_id = db.Column(db.Integer, db.ForeignKey('commandes.id'), nullable=False, index=True)
    type = db.Column(db.String(20), nullable=False)  # 'echange' ou 'retour'
    motif = db.Column(db.Text)
    lignes = db.Column(db.JSON, nullable=False)  # [{nom, prix, quantite, article_id}]
    montant = db.Column(db.Float, nullable=False, default=0)
    date = db.Column(db.DateTime, default=datetime.utcnow)

    commande = db.relationship('Commande', backref=db.backref('retours', cascade='all, delete-orphan',
                                                              order_by='Retour.date'))

    @property
    def type_libelle(self):
        return 'Échange' if self.type == 'echange' else 'Retour définitif'


class MouvementCaisse(db.Model):
    """Entrée (+) ou sortie (−) d'argent de la caisse de la boutique. Le solde est la somme."""
    __tablename__ = 'mouvements_caisse'

    TYPES = {
        'versement': ('Versement livreur', 'bg-green-100 text-green-800'),
        'vente_directe': ('Vente en boutique', 'bg-green-100 text-green-800'),
        'creance': ('Paiement de créance', 'bg-green-100 text-green-800'),
        'apport': ('Apport', 'bg-blue-100 text-blue-800'),
        'charge': ('Charge', 'bg-red-100 text-red-800'),
        'paiement_livreur': ('Paiement livreur', 'bg-purple-100 text-purple-800'),
        'remboursement': ('Remboursement client', 'bg-orange-100 text-orange-800'),
        'retrait': ('Retrait', 'bg-gray-100 text-gray-800'),
        'correction': ('Correction', 'bg-gray-100 text-gray-800'),
        'mobile_money': ('Mixx / Flooz', 'bg-yellow-100 text-yellow-800'),
    }
    CATEGORIES = ['Achat de marchandises', 'Loyer', 'Électricité / eau', 'Internet / téléphone', 'Transport',
                  'Salaires', 'Publicité', 'Emballage', 'Impôts / taxes', 'Divers']

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    date = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    type = db.Column(db.String(20), nullable=False)
    categorie = db.Column(db.String(50))
    libelle = db.Column(db.String(200))
    montant = db.Column(db.Float, nullable=False)
    livreur_id = db.Column(db.Integer, db.ForeignKey('livreurs.id'), nullable=True)
    commande_id = db.Column(db.Integer, db.ForeignKey('commandes.id'), nullable=True)
    par = db.Column(db.String(120), nullable=True)   # qui a enregistré le mouvement

    boutique = db.relationship('Boutique', backref=db.backref('mouvements_caisse', cascade='all, delete-orphan', lazy='dynamic'))
    livreur = db.relationship('Livreur')
    commande = db.relationship('Commande')

    @property
    def type_libelle(self):
        return self.TYPES.get(self.type, (self.type, ''))[0]

    @property
    def type_classe(self):
        return self.TYPES.get(self.type, ('', 'bg-gray-100 text-gray-800'))[1]


class CodePromo(db.Model):
    """Code de réduction (ex. LIVE10 pour un live TikTok)."""
    __tablename__ = 'codes_promo'
    __table_args__ = (db.UniqueConstraint('boutique_id', 'code', name='uq_code_promo_boutique'),)

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    code = db.Column(db.String(30), nullable=False)
    type = db.Column(db.String(15), nullable=False, default='pourcentage')   # 'pourcentage' ou 'montant'
    valeur = db.Column(db.Float, nullable=False)
    minimum = db.Column(db.Float, nullable=True)            # achat minimum en FCFA (articles)
    min_articles = db.Column(db.Integer, nullable=True)     # nombre minimum d'articles dans la commande
    date_fin = db.Column(db.Date, nullable=True)
    utilisations_max = db.Column(db.Integer, nullable=True)
    utilisations = db.Column(db.Integer, nullable=False, default=0)
    affiche = db.Column(db.Boolean, nullable=False, default=False)   # annoncé en haut du catalogue
    une_fois_par_client = db.Column(db.Boolean, nullable=False, default=False, server_default='0')  # 1 seule fois par téléphone
    actif = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    boutique = db.relationship('Boutique', backref=db.backref('codes_promo', cascade='all, delete-orphan'))

    @property
    def libelle(self):
        if self.type == 'pourcentage':
            return f"-{self.valeur:g} %"
        return f"-{self.valeur:,.0f} FCFA".replace(',', ' ')

    @property
    def conditions(self):
        """Ex. « dès 2 articles et 10 000 FCFA d'achat »."""
        morceaux = []
        if self.min_articles and self.min_articles > 1:
            morceaux.append(f"{self.min_articles} articles")
        if self.minimum:
            morceaux.append(f"{self.minimum:,.0f} FCFA d'achat".replace(',', ' '))
        return ('dès ' + ' et '.join(morceaux)) if morceaux else ''



class AbonnementPush(db.Model):
    """Téléphone d'un client qui a accepté d'être prévenu (notification qui sonne)
    pour une commande : « Votre livreur est arrivé »."""
    __tablename__ = 'abonnements_push'

    id = db.Column(db.Integer, primary_key=True)
    commande_id = db.Column(db.Integer, db.ForeignKey('commandes.id'), nullable=False, index=True)
    endpoint = db.Column(db.String(1000), nullable=False)
    cle_p256dh = db.Column(db.String(200), nullable=False)
    cle_auth = db.Column(db.String(100), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    commande = db.relationship('Commande', backref=db.backref('abonnements_push', cascade='all, delete-orphan'))


class AbonnementNouveautes(db.Model):
    """Téléphone d'un client qui veut être prévenu des nouveautés d'une boutique."""
    __tablename__ = 'abonnements_nouveautes'
    __table_args__ = (db.UniqueConstraint('boutique_id', 'endpoint', name='uq_nouveautes_boutique_endpoint'),)

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    endpoint = db.Column(db.String(1000), nullable=False)
    cle_p256dh = db.Column(db.String(200), nullable=False)
    cle_auth = db.Column(db.String(100), nullable=False)
    telephone = db.Column(db.String(30), nullable=True)      # si le client a déjà commandé sur ce téléphone
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    derniere_notif = db.Column(db.DateTime, nullable=True)

    boutique = db.relationship('Boutique', backref=db.backref('abonnements_nouveautes', cascade='all, delete-orphan', lazy='dynamic'))


class DemandeArticle(db.Model):
    """Un client voulait un article épuisé : il laisse un message et sera prévenu à son retour."""
    __tablename__ = 'demandes_articles'

    ATTENTE, PREVENU, CLASSEE = 'attente', 'prevenu', 'classee'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    article_id = db.Column(db.Integer, db.ForeignKey('articles.id', ondelete='CASCADE'), nullable=False, index=True)
    variante = db.Column(db.String(300), nullable=True)          # clé « Couleur=Noir|Pointure=42 » (None = l'article)
    variante_libelle = db.Column(db.String(150), nullable=True)  # « Pointure 42, Noir »
    nom = db.Column(db.String(100), nullable=False)
    telephone = db.Column(db.String(30), nullable=False)
    message = db.Column(db.Text, nullable=True)
    quantite = db.Column(db.Integer, nullable=False, default=1)
    # Notification sur le téléphone du client (s'il l'a acceptée)
    endpoint = db.Column(db.String(1000), nullable=True)
    cle_p256dh = db.Column(db.String(200), nullable=True)
    cle_auth = db.Column(db.String(100), nullable=True)
    statut = db.Column(db.String(10), nullable=False, default='attente', index=True)
    revenu_at = db.Column(db.DateTime, nullable=True)       # l'article est revenu (client sans notification : à prévenir)
    prevenu_at = db.Column(db.DateTime, nullable=True)
    prevenu_par = db.Column(db.String(60), nullable=True)   # « notification automatique », nom du vendeur…
    vue = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    article = db.relationship('Article', backref=db.backref('demandes', cascade='all, delete-orphan', lazy='dynamic'))
    boutique = db.relationship('Boutique', backref=db.backref('demandes_articles', cascade='all, delete-orphan', lazy='dynamic'))

    @property
    def notifiable(self):
        return bool(self.endpoint and self.cle_p256dh and self.cle_auth)

    @property
    def designation(self):
        return self.article.nom + (f' ({self.variante_libelle})' if self.variante_libelle else '')


class Parametre(db.Model):
    """Réglages techniques de l'application (ex. clés des notifications)."""
    __tablename__ = 'parametres'

    cle = db.Column(db.String(50), primary_key=True)
    valeur = db.Column(db.Text, nullable=False)


class Formule(db.Model):
    """Formule d'abonnement LivraPlus (modifiable par la boutique gestionnaire : prix, limites…)."""
    __tablename__ = 'formules'

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False)      # repris dans Boutique.formule
    nom = db.Column(db.String(40), nullable=False)
    prix = db.Column(db.Float, nullable=False, default=0)             # FCFA par mois (0 = gratuit)
    articles = db.Column(db.Integer, nullable=True)                   # maximum d'articles en vente (vide = illimité)
    videos = db.Column(db.Integer, nullable=True)                     # maximum de vidéos (vide = illimité)
    module = db.Column(db.Boolean, nullable=False, default=True)      # vente au comptoir et outils « Ma Boutique »
    essai_jours = db.Column(db.Integer, nullable=True)                # gratuite + jours > 0 : essai, puis blocage
    couleur = db.Column(db.String(30), nullable=False, default='indigo')
    icone = db.Column(db.String(30), nullable=False, default='fa-star')
    ordre = db.Column(db.Integer, nullable=False, default=0)
    visible = db.Column(db.Boolean, nullable=False, default=True)     # proposée aux boutiques
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Live(db.Model):
    """Live de vente d'une boutique (voir lives.py) : la vidéo passe par YouTube / Facebook / TikTok (en
    attendant notre propre serveur vidéo), les articles, commentaires, cœurs et commandes sont chez nous."""
    __tablename__ = 'lives'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    code = db.Column(db.String(12), unique=True, nullable=False)          # lien public /live/<code>
    titre = db.Column(db.String(120), nullable=False)
    plateforme = db.Column(db.String(20), nullable=True)                  # youtube | facebook | tiktok | instagram | autre
    lien = db.Column(db.String(500), nullable=True)                       # lien du live (ou du replay)
    statut = db.Column(db.String(12), nullable=False, default='prevu')    # prevu | en_direct | termine
    prevu_le = db.Column(db.DateTime, nullable=True)
    debut = db.Column(db.DateTime, nullable=True)
    fin = db.Column(db.DateTime, nullable=True)
    articles = db.Column(db.JSON, nullable=True)                          # ids des articles montrés, dans l'ordre
    epingle_id = db.Column(db.Integer, nullable=True)                     # article mis en avant à l'écran
    coeurs = db.Column(db.Integer, nullable=False, default=0)
    spectateurs_max = db.Column(db.Integer, nullable=False, default=0)
    en_revue = db.Column(db.Boolean, nullable=False, default=False)      # signalé plusieurs fois : retiré du fil, à vérifier
    interrompu = db.Column(db.Boolean, nullable=False, default=False)    # coupé par la modération
    flash = db.Column(db.JSON, nullable=True)                             # prix flash en cours (lives_vente.py)
    promo_code = db.Column(db.String(30), nullable=True)                  # code promo annoncé pendant le live
    auto_reponses = db.Column(db.Boolean, nullable=False, default=True)   # répondre seul à « prix ? », « dispo ? »…
    gagnant = db.Column(db.JSON, nullable=True)                           # dernier tirage au sort
    rappel_envoye = db.Column(db.Boolean, nullable=False, default=False)  # rappel « le live commence dans 15 min »
    sponsorise_jusqua = db.Column(db.DateTime, nullable=True)             # en tête du fil (payé à la plateforme)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    boutique = db.relationship('Boutique', backref=db.backref('lives', cascade='all, delete-orphan', lazy='dynamic'))


class Signalement(db.Model):
    """Signalement d'un client (ou automatique) : un live, un commentaire ou une boutique (moderation.py)."""
    __tablename__ = 'signalements'

    id = db.Column(db.Integer, primary_key=True)
    cible_type = db.Column(db.String(12), nullable=False)                 # live | message | boutique
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id', ondelete='CASCADE'), nullable=False, index=True)
    live_id = db.Column(db.Integer, nullable=True, index=True)
    message_id = db.Column(db.Integer, nullable=True)
    motif = db.Column(db.String(20), nullable=False)
    details = db.Column(db.Text, nullable=True)
    contact = db.Column(db.String(120), nullable=True)
    signaleur = db.Column(db.String(40), nullable=True)                   # clé anonyme du client, ou 'auto'
    statut = db.Column(db.String(10), nullable=False, default='ouvert')   # ouvert | traite | rejete
    decision = db.Column(db.String(120), nullable=True)
    traite_par = db.Column(db.String(120), nullable=True)
    traite_le = db.Column(db.DateTime, nullable=True)
    date = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    boutique = db.relationship('Boutique', backref=db.backref('signalements', cascade='all, delete-orphan', lazy='dynamic'))


class Sanction(db.Model):
    """Sanction d'une boutique : avertissement, lives suspendus, compte suspendu, bannissement (moderation.py)."""
    __tablename__ = 'sanctions'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id', ondelete='CASCADE'), nullable=False, index=True)
    type = db.Column(db.String(20), nullable=False)
    motif = db.Column(db.String(20), nullable=False)
    details = db.Column(db.Text, nullable=True)
    debut = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    fin = db.Column(db.DateTime, nullable=True)                           # None = sans fin (banni / jusqu'à nouvel ordre)
    par = db.Column(db.String(120), nullable=True)
    signalement_id = db.Column(db.Integer, nullable=True)
    levee = db.Column(db.Boolean, nullable=False, default=False)
    levee_le = db.Column(db.DateTime, nullable=True)
    levee_par = db.Column(db.String(120), nullable=True)
    levee_raison = db.Column(db.String(300), nullable=True)
    appel_texte = db.Column(db.Text, nullable=True)
    appel_statut = db.Column(db.String(12), nullable=True)                # en_attente | acceptee | refusee
    appel_le = db.Column(db.DateTime, nullable=True)
    appel_reponse = db.Column(db.Text, nullable=True)

    boutique = db.relationship('Boutique', backref=db.backref('sanctions', cascade='all, delete-orphan', lazy='dynamic'))


class LiveMessage(db.Model):
    __tablename__ = 'lives_messages'

    id = db.Column(db.Integer, primary_key=True)
    live_id = db.Column(db.Integer, db.ForeignKey('lives.id', ondelete='CASCADE'), nullable=False, index=True)
    nom = db.Column(db.String(40), nullable=False)
    texte = db.Column(db.String(200), nullable=False)
    de_boutique = db.Column(db.Boolean, nullable=False, default=False)
    masque = db.Column(db.Boolean, nullable=False, default=False)
    spectateur = db.Column(db.String(32), nullable=True)
    achat_article_id = db.Column(db.Integer, nullable=True)            # commentaire d'achat (« J'achète 3 »)
    date = db.Column(db.DateTime, default=datetime.utcnow)

    live = db.relationship('Live', backref=db.backref('messages', cascade='all, delete-orphan', lazy='dynamic'))


class Avis(db.Model):
    """Avis d'un client sur une commande livrée (note sur 5), visible sur les lives et le profil de la boutique."""
    __tablename__ = 'avis'

    id = db.Column(db.Integer, primary_key=True)
    commande_id = db.Column(db.Integer, db.ForeignKey('commandes.id', ondelete='CASCADE'), unique=True, nullable=False)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id', ondelete='CASCADE'), nullable=False, index=True)
    note = db.Column(db.Integer, nullable=False)
    texte = db.Column(db.Text, nullable=True)
    nom = db.Column(db.String(40), nullable=True)
    reponse = db.Column(db.Text, nullable=True)                 # réponse de la boutique
    reponse_le = db.Column(db.DateTime, nullable=True)
    masque = db.Column(db.Boolean, nullable=False, default=False)   # masqué par la modération
    date = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class VerificationIdentite(db.Model):
    """Pièce d'identité + selfie du vendeur, vérifiés par la modération (jamais publics)."""
    __tablename__ = 'verifications_identite'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id', ondelete='CASCADE'), nullable=False, index=True)
    nom_complet = db.Column(db.String(120), nullable=False)
    piece = db.deferred(db.Column(db.LargeBinary, nullable=False))
    piece_mime = db.Column(db.String(30), nullable=False)
    selfie = db.deferred(db.Column(db.LargeBinary, nullable=False))
    selfie_mime = db.Column(db.String(30), nullable=False)
    statut = db.Column(db.String(12), nullable=False, default='en_attente')   # en_attente | validee | refusee
    motif = db.Column(db.String(300), nullable=True)
    traite_par = db.Column(db.String(120), nullable=True)
    traite_le = db.Column(db.DateTime, nullable=True)
    date = db.Column(db.DateTime, default=datetime.utcnow)

    boutique = db.relationship('Boutique', backref=db.backref('verifications', cascade='all, delete-orphan', lazy='dynamic'))


class VideoLike(db.Model):
    """« J'aime » sur la vidéo d'un article (fil des vidéos LivraLive)."""
    __tablename__ = 'videos_likes'
    __table_args__ = (db.UniqueConstraint('article_id', 'cle', name='uq_video_like'),)

    id = db.Column(db.Integer, primary_key=True)
    article_id = db.Column(db.Integer, db.ForeignKey('articles.id', ondelete='CASCADE'), nullable=False, index=True)
    cle = db.Column(db.String(32), nullable=False)
    date = db.Column(db.DateTime, default=datetime.utcnow)


class Publication(db.Model):
    """Publication libre d'une boutique dans le fil LivraLive (vidéo ou photos : article, coulisses, comédie…)."""
    __tablename__ = 'publications'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id', ondelete='CASCADE'), nullable=False, index=True)
    legende = db.Column(db.String(500), nullable=True)
    video_url = db.Column(db.String(50), nullable=True)
    photos_urls = db.Column(db.JSON, nullable=True)
    article_id = db.Column(db.Integer, db.ForeignKey('articles.id', ondelete='SET NULL'), nullable=True)  # article à commander
    masque = db.Column(db.Boolean, nullable=False, default=False)      # caché par la modération
    partages = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    boutique = db.relationship('Boutique')
    article = db.relationship('Article')


class PublicationLike(db.Model):
    __tablename__ = 'publications_likes'
    __table_args__ = (db.UniqueConstraint('publication_id', 'cle', name='uq_publication_like'),)

    id = db.Column(db.Integer, primary_key=True)
    publication_id = db.Column(db.Integer, db.ForeignKey('publications.id', ondelete='CASCADE'), nullable=False, index=True)
    cle = db.Column(db.String(32), nullable=False)
    date = db.Column(db.DateTime, default=datetime.utcnow)


class PublicationCommentaire(db.Model):
    __tablename__ = 'publications_commentaires'

    id = db.Column(db.Integer, primary_key=True)
    publication_id = db.Column(db.Integer, db.ForeignKey('publications.id', ondelete='CASCADE'), nullable=False, index=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id', ondelete='CASCADE'), nullable=False, index=True)
    cle = db.Column(db.String(32), nullable=True)
    nom = db.Column(db.String(40), nullable=False)
    texte = db.Column(db.String(300), nullable=False)
    de_boutique = db.Column(db.Boolean, nullable=False, default=False)
    masque = db.Column(db.Boolean, nullable=False, default=False)
    date = db.Column(db.DateTime, default=datetime.utcnow)


class Favori(db.Model):
    """Favori (signet) d'un téléphone sur une vidéo d'article (type 'a') ou une publication (type 'p')."""
    __tablename__ = 'favoris'
    __table_args__ = (db.UniqueConstraint('type', 'cible_id', 'cle', name='uq_favori'),)

    id = db.Column(db.Integer, primary_key=True)
    type = db.Column(db.String(1), nullable=False)
    cible_id = db.Column(db.Integer, nullable=False, index=True)
    cle = db.Column(db.String(32), nullable=False, index=True)
    date = db.Column(db.DateTime, default=datetime.utcnow)


class VideoCommentaire(db.Model):
    """Commentaire sous la vidéo d'un article."""
    __tablename__ = 'videos_commentaires'

    id = db.Column(db.Integer, primary_key=True)
    article_id = db.Column(db.Integer, db.ForeignKey('articles.id', ondelete='CASCADE'), nullable=False, index=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id', ondelete='CASCADE'), nullable=False, index=True)
    cle = db.Column(db.String(32), nullable=True)
    nom = db.Column(db.String(40), nullable=False)
    texte = db.Column(db.String(300), nullable=False)
    de_boutique = db.Column(db.Boolean, nullable=False, default=False)
    masque = db.Column(db.Boolean, nullable=False, default=False)
    date = db.Column(db.DateTime, default=datetime.utcnow)


class AbonneLive(db.Model):
    """Abonné d'une boutique sur LivraLive (téléphone reconnu par une clé anonyme), comme « S'abonner » sur TikTok."""
    __tablename__ = 'abonnes_live'
    __table_args__ = (db.UniqueConstraint('boutique_id', 'cle', name='uq_abonne_live'),)

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id', ondelete='CASCADE'), nullable=False, index=True)
    cle = db.Column(db.String(32), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class LiveSpectateur(db.Model):
    __tablename__ = 'lives_spectateurs'
    __table_args__ = (db.UniqueConstraint('live_id', 'cle', name='uq_live_spectateur'),)

    id = db.Column(db.Integer, primary_key=True)
    live_id = db.Column(db.Integer, db.ForeignKey('lives.id', ondelete='CASCADE'), nullable=False, index=True)
    cle = db.Column(db.String(32), nullable=False)
    vu_a = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class OperationMomo(db.Model):
    """Opération Mixx by Yas / Moov Money (Flooz) au kiosque de la boutique (voir momo.py).
    delta_solde / delta_especes : effet sur le solde électronique de l'opérateur et sur les espèces du kiosque."""
    __tablename__ = 'operations_momo'
    __table_args__ = (db.UniqueConstraint('boutique_id', 'operateur', 'numero', name='uq_momo_numero'),)

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    operateur = db.Column(db.String(10), nullable=False)            # 'mixx' | 'flooz'
    type = db.Column(db.String(15), nullable=False)                 # depot | retrait | transfert | recharge | ajustement
    numero = db.Column(db.Integer, nullable=False)                  # référence LivraPlus : MX-0001 / FL-0001
    montant = db.Column(db.Float, nullable=False, default=0)
    frais = db.Column(db.Float, nullable=False, default=0)          # gagné par la boutique
    frais_grille = db.Column(db.Float, nullable=True)               # frais proposés par la grille (pour voir les modifications)
    delta_solde = db.Column(db.Float, nullable=False, default=0)
    delta_especes = db.Column(db.Float, nullable=False, default=0)
    telephone = db.Column(db.String(30), nullable=True)             # client (ou destinataire d'un transfert)
    client_telephone = db.Column(db.String(30), nullable=True)      # transfert : celui qui paie
    sms_ref = db.Column(db.String(80), nullable=True)               # référence du SMS de l'opérateur
    marchand = db.Column(db.Boolean, nullable=False, default=False) # payé par le code marchand de la boutique : sans frais
    annule_motif = db.Column(db.String(200), nullable=True)
    note = db.Column(db.String(200), nullable=True)
    photo = db.deferred(db.Column(db.LargeBinary, nullable=True))
    photo_mime = db.Column(db.String(30), nullable=True)
    par = db.Column(db.String(120), nullable=True)
    date = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    annulee = db.Column(db.Boolean, nullable=False, default=False)
    annulee_par = db.Column(db.String(120), nullable=True)
    mouvement_id = db.Column(db.Integer, nullable=True)             # caisse de la boutique (mode « avec la boutique »)

    boutique = db.relationship('Boutique', backref=db.backref('operations_momo', cascade='all, delete-orphan', lazy='dynamic'))

    @property
    def ref(self):
        return ('MX-' if self.operateur == 'mixx' else 'FL-') + f'{self.numero:04d}'


class PaiementAbonnement(db.Model):
    """Paiement d'un mois d'abonnement LivraPlus par une boutique."""
    __tablename__ = 'paiements_abonnement'

    MODES = {'mixx': 'Mixx by Yas', 'moov': 'Moov Money (Flooz)', 'banque': 'Dépôt / virement bancaire', 'especes': 'Espèces'}

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id'), nullable=False, index=True)
    mois = db.Column(db.String(7), nullable=False)                 # mois payé, 'AAAA-MM'
    montant = db.Column(db.Float, nullable=False)
    mode = db.Column(db.String(20), nullable=False)
    reference = db.Column(db.String(80), nullable=True)            # référence du dépôt (sauf espèces)
    date_paiement = db.Column(db.Date, nullable=False)             # date du dépôt
    par = db.Column(db.String(120), nullable=True)
    statut = db.Column(db.String(10), nullable=False, default='valide')   # 'valide' ou 'annule' (par l'admin)
    mouvement_id = db.Column(db.Integer, nullable=True)            # charge correspondante dans la caisse
    # Déclaré par la boutique : à vérifier par la boutique gestionnaire (encaissé par elle : déjà vérifié)
    verifie = db.Column(db.Boolean, nullable=False, default=False)
    verifie_le = db.Column(db.DateTime, nullable=True)
    # Preuve facultative (capture d'écran Mixx / Flooz, bordereau en PDF) : chargée seulement quand on l'affiche
    preuve = db.deferred(db.Column(db.LargeBinary, nullable=True))
    preuve_mime = db.Column(db.String(30), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    boutique = db.relationship('Boutique', backref=db.backref('paiements_abonnement', cascade='all, delete-orphan',
                                                              order_by='PaiementAbonnement.mois.desc()'))

    @property
    def mode_libelle(self):
        return self.MODES.get(self.mode, self.mode)

    @property
    def numero_recu(self):
        return f"AB-{(self.created_at or datetime.utcnow()).year}-{self.id:05d}"

    @property
    def mois_libelle(self):
        annee, mois = map(int, self.mois.split('-'))
        return ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août',
                'septembre', 'octobre', 'novembre', 'décembre'][mois - 1] + f' {annee}'


class Administrateur(db.Model):
    """Compte de l'administrateur global LivraPlus (identifiants modifiables, mot de passe chiffré)."""
    __tablename__ = 'administrateurs'

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    mot_de_passe_hash = db.Column(db.String(255), nullable=False)
    derniere_connexion = db.Column(db.DateTime, nullable=True)
    modifie_le = db.Column(db.DateTime, default=datetime.utcnow)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def set_mot_de_passe(self, mot_de_passe):
        self.mot_de_passe_hash = generate_password_hash(mot_de_passe)
        self.modifie_le = datetime.utcnow()

    def verifier_mot_de_passe(self, mot_de_passe):
        return check_password_hash(self.mot_de_passe_hash, mot_de_passe or '')


class PositionLivreur(db.Model):
    """Position GPS d'un livreur pendant ses courses (gardée 30 jours)."""
    __tablename__ = 'positions_livreurs'
    __table_args__ = (db.Index('ix_positions_livreur_date', 'livreur_id', 'created_at'),)

    id = db.Column(db.Integer, primary_key=True)
    livreur_id = db.Column(db.Integer, db.ForeignKey('livreurs.id', ondelete='CASCADE'), nullable=False)
    lat = db.Column(db.Float, nullable=False)
    lng = db.Column(db.Float, nullable=False)
    precision = db.Column(db.Integer, nullable=True)      # en mètres
    vitesse = db.Column(db.Float, nullable=True)          # km/h
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    livreur = db.relationship('Livreur', backref=db.backref('positions', cascade='all, delete-orphan', lazy='dynamic'))


class AbonnementPushBoutique(db.Model):
    """Téléphone de la boutique qui sonne à chaque nouvelle commande (notification)."""
    __tablename__ = 'abonnements_push_boutique'

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id', ondelete='CASCADE'), nullable=False, index=True)
    endpoint = db.Column(db.String(1000), nullable=False, unique=True)
    cle_p256dh = db.Column(db.String(200), nullable=False)
    cle_auth = db.Column(db.String(100), nullable=False)
    qui = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    boutique = db.relationship('Boutique', backref=db.backref('abonnements_push', cascade='all, delete-orphan'))


# ==================== DISCUSSIONS (boutique, livreurs, clients) ====================

class Discussion(db.Model):
    """Fil de discussion : soit une commande (boutique + livreur + client),
    soit la discussion générale de la boutique avec ses livreurs (commande_id vide)."""
    __tablename__ = 'discussions'
    __table_args__ = (db.UniqueConstraint('commande_id', name='uq_discussion_commande'),)

    id = db.Column(db.Integer, primary_key=True)
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id', ondelete='CASCADE'), nullable=False, index=True)
    commande_id = db.Column(db.Integer, db.ForeignKey('commandes.id', ondelete='CASCADE'), nullable=True)
    livreur_id = db.Column(db.Integer, db.ForeignKey('livreurs.id', ondelete='CASCADE'), nullable=True)   # discussion privée
    # Discussion interne de l'équipe (sans livreurs ni clients) : 'tous' = gérant + vendeurs,
    # 'vendeur:<id>' = gérant + ce vendeur seulement
    equipe = db.Column(db.String(30), nullable=True, index=True)
    dernier_message_at = db.Column(db.DateTime, nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    boutique = db.relationship('Boutique', backref=db.backref('discussions', cascade='all, delete-orphan', lazy='dynamic'))
    commande = db.relationship('Commande', backref=db.backref('discussion', uselist=False, cascade='all, delete-orphan'))
    livreur = db.relationship('Livreur', backref=db.backref('discussion_privee', cascade='all, delete-orphan'))

    @property
    def est_generale(self):
        """Boutique + tous ses livreurs."""
        return self.commande_id is None and self.livreur_id is None and not self.equipe

    @property
    def vendeur_id(self):
        """Discussion privée gérant ↔ vendeur : l'id du vendeur."""
        return int(self.equipe.split(':')[1]) if (self.equipe or '').startswith('vendeur:') else None

    @property
    def est_privee(self):
        """Boutique + un seul livreur (les autres ne la voient pas)."""
        return self.commande_id is None and self.livreur_id is not None


class MediaMessage(db.Model):
    """Photo ou message vocal envoyé dans une discussion (lien secret, jamais devinable)."""
    __tablename__ = 'medias_messages'

    id = db.Column(db.Integer, primary_key=True)
    cle = db.Column(db.String(32), unique=True, nullable=False, index=True, default=lambda: secrets.token_urlsafe(16))
    boutique_id = db.Column(db.Integer, db.ForeignKey('boutiques.id', ondelete='CASCADE'), nullable=False, index=True)
    mime = db.Column(db.String(60), nullable=False)
    donnees = db.Column(db.LargeBinary, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Message(db.Model):
    __tablename__ = 'messages'
    TYPES = ('texte', 'photo', 'audio', 'position')

    id = db.Column(db.Integer, primary_key=True)
    discussion_id = db.Column(db.Integer, db.ForeignKey('discussions.id', ondelete='CASCADE'), nullable=False, index=True)
    auteur = db.Column(db.String(30), nullable=False)        # 'boutique', 'client' ou 'livreur:<id>'
    auteur_nom = db.Column(db.String(120), nullable=False)
    type = db.Column(db.String(10), nullable=False, default='texte')
    texte = db.Column(db.Text, nullable=True)
    media_id = db.Column(db.Integer, db.ForeignKey('medias_messages.id', ondelete='SET NULL'), nullable=True)
    duree = db.Column(db.Integer, nullable=True)             # secondes (audio)
    lat = db.Column(db.Float, nullable=True)
    lng = db.Column(db.Float, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    discussion = db.relationship('Discussion', backref=db.backref('messages', cascade='all, delete-orphan',
                                                                  lazy='dynamic', order_by='Message.id'))
    media = db.relationship('MediaMessage')


class LectureDiscussion(db.Model):
    """Jusqu'où chaque participant a lu (« boutique », « client », « livreur:<id> »)."""
    __tablename__ = 'lectures_discussions'
    __table_args__ = (db.UniqueConstraint('discussion_id', 'qui', name='uq_lecture_qui'),)

    id = db.Column(db.Integer, primary_key=True)
    discussion_id = db.Column(db.Integer, db.ForeignKey('discussions.id', ondelete='CASCADE'), nullable=False, index=True)
    qui = db.Column(db.String(30), nullable=False)
    dernier_lu_id = db.Column(db.Integer, nullable=False, default=0)
    lu_at = db.Column(db.DateTime, default=datetime.utcnow)

    discussion = db.relationship('Discussion', backref=db.backref('lectures', cascade='all, delete-orphan'))


class AbonnementPushLivreur(db.Model):
    """Téléphone du livreur qui sonne (nouvelle course, nouveau message)."""
    __tablename__ = 'abonnements_push_livreur'

    id = db.Column(db.Integer, primary_key=True)
    livreur_id = db.Column(db.Integer, db.ForeignKey('livreurs.id', ondelete='CASCADE'), nullable=False, index=True)
    endpoint = db.Column(db.String(1000), nullable=False, unique=True)
    cle_p256dh = db.Column(db.String(200), nullable=False)
    cle_auth = db.Column(db.String(100), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    livreur = db.relationship('Livreur', backref=db.backref('abonnements_push', cascade='all, delete-orphan'))
