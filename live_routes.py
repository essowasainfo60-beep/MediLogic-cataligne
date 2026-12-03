"""Lives : le studio de la boutique (dans LivraPlus) et l'application publique LivraLive (/live)."""
import secrets
from datetime import datetime

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, session, url_for, Response
from flask_login import login_required

import lives
import lives_vente
import lives_social
import notifications
import confiance
import livestream
import messages_whatsapp as msg
import modules_boutique
import stock
from boutique_routes import boutique_bp, boutique_connectee, qui, GESTION
from models import db, Article, Boutique, CodePromo, Live
from urllib.parse import quote

live_bp = Blueprint('live', __name__)

STUDIO = {'lives_liste', 'lives_creer', 'live_studio', 'live_modifier', 'live_demarrer', 'live_terminer', 'live_epingler',
          'live_etat', 'live_repondre', 'live_masquer', 'live_supprimer', 'live_bloquer', 'live_flash', 'live_flash_stop',
          'live_promo', 'live_auto', 'live_tirage', 'live_jeton'}
GESTION.update(STUDIO)           # gérant et gestionnaire (pas les vendeurs)


def _fcfa(n):
    return f"{n or 0:,.0f} F".replace(',', ' ')


def _live_boutique(live_id):
    live = db.session.get(Live, live_id)
    if not live or live.boutique_id != boutique_connectee().id:
        abort(404)
    return live


def _lire_moment(valeur):
    for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%d'):
        try:
            return datetime.strptime((valeur or '').strip(), fmt)
        except ValueError:
            pass
    return None


# ==================== STUDIO (boutique) ====================

@boutique_bp.route('/lives')
@login_required
def lives_liste():
    b = boutique_connectee()
    liste = Live.query.filter_by(boutique_id=b.id).order_by(Live.created_at.desc()).limit(50).all()
    articles = Article.query.filter_by(boutique_id=b.id, archive=False).order_by(Article.numero).all()
    return render_template('boutique/lives.html', lives_=liste, articles=articles, statuts=lives.STATUTS, video_branchee=livestream.branche(),
                           nom_appli=lives.NOM_APPLI, bilans={l.id: lives.bilan(l) for l in liste}, fcfa=_fcfa)


def _peut_faire_un_live(b):
    """Règles acceptées et pas de sanction qui interdit les lives. Renvoie None, ou une redirection."""
    import moderation
    if not moderation.regles_a_jour(b):
        flash('Avant votre premier live, lisez et acceptez les règles de la communauté.', 'warning')
        return redirect(url_for('boutique.regles_page', suite=request.path))
    s = moderation.lives_bloques(b)
    if s:
        fin = f" jusqu'au {s.fin.strftime('%d/%m/%Y à %H:%M')}" if s.fin else ''
        flash(f"Vos lives sont suspendus{fin} ({moderation.MOTIFS.get(s.motif, s.motif)}). Voir « Avertissements et sanctions ».", 'danger')
        return redirect(url_for('boutique.mes_sanctions'))
    return None


def _verifier_produits(live):
    """Produit interdit possible dans le titre ou les articles : signalé automatiquement à la modération."""
    import moderation
    textes = [live.titre] + [a.nom for a in lives.articles_du_live(live)]
    suspects = moderation.produits_suspects(textes)
    if suspects:
        moderation.signalement_auto(live.boutique, 'interdit', 'Détecté automatiquement : ' + ', '.join(suspects), live=live)


@boutique_bp.route('/lives', methods=['POST'])
@login_required
def lives_creer():
    b = boutique_connectee()
    bloque = _peut_faire_un_live(b)
    if bloque:
        return bloque
    live, erreur = lives.enregistrer(b, None, request.form.get('titre'), request.form.get('lien'),
                                     request.form.getlist('articles'), _lire_moment(request.form.get('prevu_le')),
                                     mode=request.form.get('mode'))
    if erreur:
        flash(erreur, 'danger')
        return redirect(url_for('boutique.lives_liste'))
    _verifier_produits(live)
    flash(f'Live « {live.titre} » créé : partagez le lien à vos clients, puis démarrez-le.', 'success')
    return redirect(url_for('boutique.live_studio', live_id=live.id))


@boutique_bp.route('/lives/<int:live_id>')
@login_required
def live_studio(live_id):
    live = _live_boutique(live_id)
    b = live.boutique
    lien_public = url_for('live.regarder', code=live.code, _external=True)
    texte = (f"🔴 {b.nom_boutique} " + ('est en live' if live.statut == 'en_direct' else 'fait un live') +
             f" : {live.titre}\nRegardez et commandez ici : {lien_public}")
    return render_template('boutique/live_studio.html', live=live, articles=lives.articles_du_live(live), video_branchee=livestream.branche(),
                           tous=Article.query.filter_by(boutique_id=b.id, archive=False).order_by(Article.numero).all(),
                           lien_public=lien_public, lien_partage='https://wa.me/?text=' + quote(texte),
                           texte_partage=texte, statuts=lives.STATUTS, plateformes=lives.PLATEFORMES,
                           integ=lives.integration(live), nom_appli=lives.NOM_APPLI, fcfa=_fcfa,
                           flash=lives_vente.flash_actif(live),
                           promos=CodePromo.query.filter_by(boutique_id=b.id, actif=True).order_by(CodePromo.code).all())


@boutique_bp.route('/lives/<int:live_id>/modifier', methods=['POST'])
@login_required
def live_modifier(live_id):
    live = _live_boutique(live_id)
    _, erreur = lives.enregistrer(live.boutique, live, request.form.get('titre'), request.form.get('lien'),
                                  request.form.getlist('articles'), _lire_moment(request.form.get('prevu_le')) or live.prevu_le,
                                  mode=request.form.get('mode') or ('livralive' if live.plateforme == 'livralive' else None))
    flash(erreur or 'Live mis à jour', 'danger' if erreur else 'success')
    return redirect(url_for('boutique.live_studio', live_id=live.id))


@boutique_bp.route('/lives/<int:live_id>/demarrer', methods=['POST'])
@login_required
def live_demarrer(live_id):
    live = _live_boutique(live_id)
    bloque = _peut_faire_un_live(live.boutique)
    if bloque:
        return bloque
    if live.interrompu:
        flash('Ce live a été coupé par la modération : créez-en un nouveau.', 'danger')
        return redirect(url_for('boutique.live_studio', live_id=live.id))
    lives.demarrer(live)
    n = 0
    if request.form.get('annoncer'):
        try:
            n = lives.annoncer(live)
        except Exception:
            n = 0
    flash('🔴 Vous êtes en direct !' + (f' {n} client(s) prévenu(s) sur leur téléphone.' if n else ''), 'success')
    return redirect(url_for('boutique.live_studio', live_id=live.id))


@boutique_bp.route('/lives/<int:live_id>/terminer', methods=['POST'])
@login_required
def live_terminer(live_id):
    live = _live_boutique(live_id)
    lives.terminer(live)
    flash('Live terminé. Le bilan est affiché ci-dessous.', 'success')
    return redirect(url_for('boutique.live_studio', live_id=live.id))


@boutique_bp.route('/lives/<int:live_id>/epingler', methods=['POST'])
@login_required
def live_epingler(live_id):
    live = _live_boutique(live_id)
    ok = lives.epingler(live, request.form.get('article_id', type=int) or (request.get_json(silent=True) or {}).get('article_id'))
    if request.is_json or request.accept_mimetypes.best == 'application/json':
        return jsonify(success=ok, epingle_id=live.epingle_id)
    return redirect(url_for('boutique.live_studio', live_id=live.id))


@boutique_bp.route('/lives/<int:live_id>/etat')
@login_required
def live_etat(live_id):
    live = _live_boutique(live_id)
    ms = lives.messages(live, request.args.get('depuis', type=int) or 0, avec_masques=True)
    f = lives_vente.flash_actif(live)
    return jsonify(statut=live.statut, spectateurs=lives.spectateurs(live), coeurs=live.coeurs or 0,
                   epingle_id=live.epingle_id, bilan=lives.bilan(live), fans=lives_vente.top_fans(live),
                   flash={'secondes': f['secondes'], 'restant': f.get('restant')} if f else None,
                   messages=[{'id': m.id, 'nom': m.nom, 'texte': m.texte, 'boutique': m.de_boutique, 'masque': m.masque,
                              'achat': bool(m.achat_article_id), 'heure': m.date.strftime('%H:%M')} for m in ms])


@boutique_bp.route('/lives/<int:live_id>/message', methods=['POST'])
@login_required
def live_repondre(live_id):
    live = _live_boutique(live_id)
    d = request.get_json(silent=True) or request.form
    m, erreur = lives.poster(live, d.get('texte'), nom=live.boutique.nom_boutique, de_boutique=True)
    return jsonify(success=not erreur, message=erreur), (400 if erreur else 200)


@boutique_bp.route('/lives/<int:live_id>/message/<int:message_id>/masquer', methods=['POST'])
@login_required
def live_masquer(live_id, message_id):
    live = _live_boutique(live_id)
    m = live.messages.filter_by(id=message_id).first_or_404()
    m.masque = not m.masque
    db.session.commit()
    return jsonify(success=True, masque=m.masque)


@boutique_bp.route('/lives/<int:live_id>/jeton', methods=['POST'])
@login_required
def live_jeton(live_id):
    """Jeton pour filmer le live depuis le téléphone de la boutique (notre propre vidéo)."""
    live = _live_boutique(live_id)
    bloque = _peut_faire_un_live(live.boutique)
    if bloque or live.interrompu or live.plateforme != 'livralive':
        return jsonify(success=False, message='Ce live ne peut pas être filmé.'), 403
    j = livestream.jeton(live, f'vendeur-{live.boutique_id}', live.boutique.nom_boutique, filmer=True)
    if not j:
        return jsonify(success=False, message='Le serveur vidéo n’est pas encore branché (Administration → Serveur vidéo).'), 503
    return jsonify(success=True, url=livestream.config()['url'], jeton=j)


@boutique_bp.route('/lives/<int:live_id>/flash', methods=['POST'])
@login_required
def live_flash(live_id):
    live = _live_boutique(live_id)
    f = request.form
    erreur = lives_vente.lancer_flash(live, f.get('article_id', type=int) or live.epingle_id, f.get('prix'), f.get('minutes'), f.get('quantite'))
    flash(erreur or '⚡ Prix flash lancé : il s’affiche chez vos clients avec le compte à rebours.', 'danger' if erreur else 'success')
    return redirect(url_for('boutique.live_studio', live_id=live.id))


@boutique_bp.route('/lives/<int:live_id>/flash/stop', methods=['POST'])
@login_required
def live_flash_stop(live_id):
    live = _live_boutique(live_id)
    lives_vente.arreter_flash(live)
    flash('Prix flash arrêté', 'success')
    return redirect(url_for('boutique.live_studio', live_id=live.id))


@boutique_bp.route('/lives/<int:live_id>/promo', methods=['POST'])
@login_required
def live_promo(live_id):
    live = _live_boutique(live_id)
    code = (request.form.get('code') or '').strip().upper()
    if code and not CodePromo.query.filter_by(boutique_id=live.boutique_id, code=code, actif=True).first():
        flash('Code promo inconnu ou inactif : créez-le d’abord dans « Codes promo ».', 'danger')
    else:
        live.promo_code = code or None
        db.session.commit()
        flash(f'Code « {code} » affiché pendant le live' if code else 'Code promo retiré', 'success')
    return redirect(url_for('boutique.live_studio', live_id=live.id))


@boutique_bp.route('/lives/<int:live_id>/auto', methods=['POST'])
@login_required
def live_auto(live_id):
    live = _live_boutique(live_id)
    live.auto_reponses = not live.auto_reponses
    db.session.commit()
    return redirect(url_for('boutique.live_studio', live_id=live.id))


@boutique_bp.route('/lives/<int:live_id>/tirage', methods=['POST'])
@login_required
def live_tirage(live_id):
    live = _live_boutique(live_id)
    gagnant = lives_vente.tirage(live)
    if request.is_json or request.accept_mimetypes.best == 'application/json':
        return jsonify(success=bool(gagnant), gagnant=gagnant)
    flash(f'🎉 Gagnant : {gagnant}' if gagnant else 'Personne n’a encore commenté ou commandé.', 'success' if gagnant else 'warning')
    return redirect(url_for('boutique.live_studio', live_id=live.id))


@boutique_bp.route('/lives/<int:live_id>/message/<int:message_id>/bloquer', methods=['POST'])
@login_required
def live_bloquer(live_id, message_id):
    """Bloque l'auteur d'un commentaire dans tous les lives de la boutique (et masque le message)."""
    live = _live_boutique(live_id)
    m = live.messages.filter_by(id=message_id).first_or_404()
    b = live.boutique
    if m.spectateur and m.spectateur not in (b.spectateurs_bloques or []):
        b.spectateurs_bloques = (b.spectateurs_bloques or []) + [m.spectateur]
    m.masque = True
    db.session.commit()
    return jsonify(success=True)


@boutique_bp.route('/lives/<int:live_id>/supprimer', methods=['POST'])
@login_required
def live_supprimer(live_id):
    live = _live_boutique(live_id)
    if live.statut == 'en_direct':
        flash('Terminez d’abord le live.', 'warning')
        return redirect(url_for('boutique.live_studio', live_id=live.id))
    db.session.delete(live)
    db.session.commit()
    flash('Live supprimé', 'success')
    return redirect(url_for('boutique.lives_liste'))


# ==================== APPLICATION PUBLIQUE (LivraLive) ====================

def _live_public(code):
    import moderation
    live = Live.query.filter_by(code=(code or '').upper()).first()
    if not live or not live.boutique.active or 'live' not in modules_boutique.actifs(live.boutique):
        return None
    if moderation.compte_bloque(live.boutique):
        return None
    return live


def _cle_spectateur():
    if not session.get('lv_cle'):
        session['lv_cle'] = secrets.token_hex(8)
    return session['lv_cle']


@live_bp.route('/manifest.json')
def manifeste():
    import json
    m = {'name': lives.NOM_APPLI, 'short_name': lives.NOM_APPLI, 'description': 'Lives de vente : regardez, commentez, commandez',
         'id': '/live/', 'start_url': '/live/', 'scope': '/', 'display': 'standalone', 'background_color': '#111827',
         'theme_color': '#be123c', 'lang': 'fr', 'orientation': 'portrait',
         'icons': [{'src': '/static/icons/icon-192.png', 'sizes': '192x192', 'type': 'image/png', 'purpose': 'any maskable'},
                   {'src': '/static/icons/icon-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any maskable'}]}
    return Response(json.dumps(m, ensure_ascii=False), mimetype='application/manifest+json')


@live_bp.route('/boutique/<int:boutique_id>/suivre', methods=['POST'])
def suivre(boutique_id):
    """S'abonner / se désabonner d'une boutique (et recevoir ses lives en notification si le téléphone l'accepte)."""
    b = db.session.get(Boutique, boutique_id)
    if not b or not b.active or 'live' not in modules_boutique.actifs(b):
        abort(404)
    d = request.get_json(silent=True) or {}
    n = lives_social.suivre(b, _cle_spectateur(), bool(d.get('suivre', True)), d.get('push'))
    return jsonify(suivi=bool(d.get('suivre', True)), abonnes=n)


@live_bp.route('/boutique/<int:boutique_id>')
def profil(boutique_id):
    """Profil d'une boutique : abonnés, lives en direct / à venir / replays, lien du catalogue."""
    import moderation
    b = db.session.get(Boutique, boutique_id)
    if not b or not b.active or 'live' not in modules_boutique.actifs(b) or moderation.compte_bloque(b):
        return render_template('client/lien_invalide.html'), 404
    tous = [l for l in Live.query.filter_by(boutique_id=b.id).order_by(Live.created_at.desc()).limit(40).all()
            if not l.interrompu and not l.en_revue]
    return render_template('live/profil.html', b=b, en_direct=[l for l in tous if l.statut == 'en_direct'],
                           a_venir=[l for l in tous if l.statut == 'prevu'],
                           replays=[l for l in tous if l.statut == 'termine' and l.lien][:12],
                           suivi=lives_social.suit(b.id, _cle_spectateur()), abonnes=lives_social.nb_abonnes(b.id),
                           nom_appli=lives.NOM_APPLI, cle_push=notifications.cles_vapid()[0],
                           catalogue='catalogue' in modules_boutique.actifs(b), note=confiance.note_boutique(b.id),
                           wa=msg.numero_wa(b.whatsapp) if b.whatsapp else '',
                           avis=confiance.avis_visibles(b.id, 10))


@live_bp.route('/moi')
def moi():
    """Mon espace : boutiques suivies, mon prénom pour les commentaires, mes commandes."""
    return render_template('live/moi.html', suivies=lives_social.boutiques_suivies(_cle_spectateur()),
                           nom_appli=lives.NOM_APPLI, actifs=modules_boutique.actifs)


@live_bp.route('/partager')
def partager():
    """Faire connaître l'application : QR code à imprimer, WhatsApp, mode d'emploi pour l'installer."""
    lien = url_for('live.accueil', _external=True)
    message = (f"📺 Découvre {lives.NOM_APPLI} : les lives des boutiques, tu regardes et tu commandes en direct !\n"
               f"Installe-la ici : {lien}\n"
               "(Android : ouvre dans Chrome puis « Installer » · iPhone : Safari → Partager → Sur l’écran d’accueil)")
    return render_template('live/partager.html', lien=lien, message=message, nom_appli=lives.NOM_APPLI)


@live_bp.route('/')
def accueil():
    """Le fil : lives en direct, puis à venir, puis replays récents, de toutes les boutiques."""
    import moderation
    visibles = [l for l in Live.query.filter(Live.statut.in_(('en_direct', 'prevu', 'termine')))
                .order_by(Live.debut.desc().nullslast(), Live.created_at.desc()).limit(120).all()
                if l.boutique.active and 'live' in modules_boutique.actifs(l.boutique) and not l.en_revue
                and not l.interrompu and not moderation.lives_bloques(l.boutique)]
    maintenant = datetime.utcnow()
    sponso = lambda l: bool(l.sponsorise_jusqua and l.sponsorise_jusqua > maintenant)
    en_direct = sorted([l for l in visibles if l.statut == 'en_direct'], key=lambda l: not sponso(l))
    a_venir = sorted([l for l in visibles if l.statut == 'prevu'], key=lambda l: (not sponso(l), l.prevu_le or l.created_at))[:20]
    replays = [l for l in visibles if l.statut == 'termine' and l.lien and l.fin
               and (datetime.utcnow() - l.fin).days < 14][:20]
    suivies = {b.id for b in lives_social.boutiques_suivies(session.get('lv_cle'))}
    mes_lives = [l for l in en_direct + a_venir if l.boutique_id in suivies]
    return render_template('live/accueil.html', en_direct=en_direct, a_venir=a_venir, replays=replays, mes_lives=mes_lives,
                           sponsorises={l.id for l in en_direct + a_venir if sponso(l)},
                           nom_appli=lives.NOM_APPLI, spectateurs={l.id: lives.spectateurs(l) for l in en_direct})


@live_bp.route('/<code>')
def regarder(code):
    live = _live_public(code)
    if not live:
        return render_template('client/lien_invalide.html'), 404
    _cle_spectateur()
    session['last_boutique_id'] = live.boutique_id          # le panier se remplit dans cette boutique
    session['live_id'] = live.id                            # la commande sera marquée « Live »
    reserves = stock.reserves(live.boutique_id)
    fiches = [lives.fiche_article(a, reserves) for a in lives.articles_du_live(live)]
    return render_template('live/regarder.html', live=live, b=live.boutique, integ=lives.integration(live),
                           suivi=lives_social.suit(live.boutique_id, session.get('lv_cle')), note=confiance.note_boutique(live.boutique_id),
                           wa=msg.numero_wa(live.boutique.whatsapp) if live.boutique.whatsapp else '',
                           abonnes=lives_social.nb_abonnes(live.boutique_id), cle_push=notifications.cles_vapid()[0],
                           fiches=fiches, nom_appli=lives.NOM_APPLI, statuts=lives.STATUTS,
                           plateforme=lives.PLATEFORMES.get(live.plateforme or '', 'le live'),
                           motifs=__import__('moderation').MOTIFS)


@live_bp.route('/<code>/jeton')
def jeton_spectateur(code):
    """Jeton pour regarder la vidéo du live (regarder seulement)."""
    live = _live_public(code)
    if not live or live.plateforme != 'livralive' or live.statut != 'en_direct':
        return jsonify(success=False), 404
    j = livestream.jeton(live, f'spect-{_cle_spectateur()}', 'Spectateur')
    if not j:
        return jsonify(success=False), 503
    return jsonify(success=True, url=livestream.config()['url'], jeton=j)


@live_bp.route('/<code>/etat')
def etat(code):
    live = _live_public(code)
    if not live:
        return jsonify(statut='introuvable'), 404
    n = lives.presence(live, _cle_spectateur()) if live.statut == 'en_direct' else lives.spectateurs(live)
    ms = lives.messages(live, request.args.get('depuis', type=int) or 0)
    f = lives_vente.flash_actif(live)
    promo = None
    if live.promo_code:
        p = CodePromo.query.filter_by(boutique_id=live.boutique_id, code=live.promo_code, actif=True).first()
        if p:
            promo = {'code': p.code, 'libelle': (f"-{p.valeur:g} %" if p.type == 'pourcentage' else f"-{p.valeur:,.0f} F".replace(',', ' '))}
    return jsonify(statut=live.statut, spectateurs=n, coeurs=live.coeurs or 0, epingle_id=live.epingle_id,
                   flash={'article_id': f['article_id'], 'prix': f['prix'], 'secondes': f['secondes'], 'restant': f.get('restant')} if f else None,
                   promo=promo, gagnant=live.gagnant, fans=lives_vente.top_fans(live),
                   messages=[{'id': m.id, 'nom': m.nom, 'texte': m.texte, 'boutique': m.de_boutique} for m in ms])


@live_bp.route('/<code>/message', methods=['POST'])
def commenter(code):
    live = _live_public(code)
    if not live:
        abort(404)
    d = request.get_json(silent=True) or request.form
    m, erreur = lives.poster(live, d.get('texte'), nom=d.get('nom'), cle=_cle_spectateur())
    if erreur:
        return jsonify(success=False, message=erreur), 400
    achat = lives_vente.intention_achat(live, m.texte)
    if achat:
        m.achat_article_id = achat['article_id']
        db.session.commit()
    else:
        lives_vente.reponse_auto(live, m.texte)
    return jsonify(success=True, achat=achat)


@live_bp.route('/<code>/coeur', methods=['POST'])
def coeur(code):
    live = _live_public(code)
    if not live or live.statut != 'en_direct':
        abort(404)
    return jsonify(coeurs=lives.coeur(live, (request.get_json(silent=True) or {}).get('n', 1)))
