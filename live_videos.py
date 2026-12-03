"""Fil des vidéos LivraLive (comme TikTok) : les vidéos d'articles des boutiques défilent, on aime, on commente,
on partage, on s'abonne, on contacte la boutique (WhatsApp, appel) et on commande sans quitter le fil.

Une vidéo = la vidéo d'un article (ajoutée dans « Nouvel article »), visible si l'article est en ligne et si la
boutique a le module « Lives (LivraLive) »."""
from datetime import datetime, timedelta

from flask import abort, jsonify, render_template, request, session, url_for
from flask_login import login_required

import lives
import lives_social
import messages_whatsapp as msg
import moderation
import modules_boutique
import stock
from boutique_routes import boutique_bp, boutique_connectee, GESTION
from live_routes import live_bp, _cle_spectateur
from models import db, Article, Boutique, VideoCommentaire, VideoLike

PAUSE = timedelta(seconds=3)
GESTION.update({'mes_videos', 'video_commentaire_masquer'})
modules_boutique.MODULES['live'][2].update({'mes_videos', 'video_commentaire_masquer'})


def _visible(article):
    b = article.boutique
    return (article.video_url and not article.archive and article.en_ligne and b.active
            and 'live' in modules_boutique.actifs(b) and not moderation.compte_bloque(b))


def _article(article_id):
    a = db.session.get(Article, article_id)
    if not a or not _visible(a):
        abort(404)
    return a


def _fiche(a, cle, reserves):
    b = a.boutique
    f = lives.fiche_article(a, reserves)
    f.update({
        'video': a.video_url, 'boutique_id': b.id, 'boutique': b.nom_boutique, 'logo': b.logo_url,
        'likes': VideoLike.query.filter_by(article_id=a.id).count(),
        'aime': bool(cle) and VideoLike.query.filter_by(article_id=a.id, cle=cle).first() is not None,
        'commentaires': VideoCommentaire.query.filter_by(article_id=a.id, masque=False).count(),
        'suivi': lives_social.suit(b.id, cle), 'abonnes': lives_social.nb_abonnes(b.id),
        'whatsapp': msg.numero_wa(b.whatsapp) if b.whatsapp else None,
        'certifie': bool(__import__('abonnement').certifie(b)),
        'lien': url_for('live.videos', depart=a.id, _external=True),
    })
    return f


@live_bp.route('/videos')
def videos():
    """Le fil « Pour toi » : d'abord les boutiques suivies, puis les vidéos les plus récentes."""
    cle = _cle_spectateur()
    suivies = {b.id for b in lives_social.boutiques_suivies(cle)}
    candidats = (Article.query.filter(Article.video_url.isnot(None), Article.archive.is_(False), Article.en_ligne.is_(True))
                 .order_by(Article.created_at.desc()).limit(300).all())
    visibles = [a for a in candidats if _visible(a)]
    visibles.sort(key=lambda a: a.boutique_id not in suivies)            # tri stable : suivies d'abord, puis récentes
    depart = request.args.get('depart', type=int)
    if depart:
        visibles.sort(key=lambda a: a.id != depart)
    if request.args.get('boutique', type=int):
        visibles = [a for a in visibles if a.boutique_id == request.args.get('boutique', type=int)]
    visibles = visibles[:80]
    reserves_par_boutique = {}
    fiches = []
    for a in visibles:
        if a.boutique_id not in reserves_par_boutique:
            reserves_par_boutique[a.boutique_id] = stock.reserves(a.boutique_id)
        fiches.append(_fiche(a, cle, reserves_par_boutique[a.boutique_id]))
    import notifications
    return render_template('live/videos.html', fiches=fiches, nom_appli=lives.NOM_APPLI, motifs=moderation.MOTIFS,
                           cle_push=notifications.cles_vapid()[0])


@live_bp.route('/video/<int:article_id>/aimer', methods=['POST'])
def video_aimer(article_id):
    a = _article(article_id)
    cle = _cle_spectateur()
    like = VideoLike.query.filter_by(article_id=a.id, cle=cle).first()
    if like:
        db.session.delete(like)
    else:
        db.session.add(VideoLike(article_id=a.id, cle=cle))
    db.session.commit()
    return jsonify(aime=not like, likes=VideoLike.query.filter_by(article_id=a.id).count())


@live_bp.route('/video/<int:article_id>/commentaires', methods=['GET', 'POST'])
def video_commentaires(article_id):
    a = _article(article_id)
    if request.method == 'POST':
        cle = _cle_spectateur()
        d = request.get_json(silent=True) or {}
        texte = ' '.join((d.get('texte') or '').split())[:300]
        if not texte:
            return jsonify(success=False, message='Message vide'), 400
        if cle in (a.boutique.spectateurs_bloques or []):
            return jsonify(success=False, message='La boutique a bloqué vos commentaires.'), 400
        refus = moderation.commentaire_refuse(texte)
        if refus:
            return jsonify(success=False, message=refus), 400
        dernier = VideoCommentaire.query.filter_by(article_id=a.id, cle=cle).order_by(VideoCommentaire.id.desc()).first()
        if dernier and datetime.utcnow() - dernier.date < PAUSE:
            return jsonify(success=False, message='Doucement 🙂 : attendez quelques secondes'), 400
        db.session.add(VideoCommentaire(article_id=a.id, boutique_id=a.boutique_id, cle=cle,
                                        nom=' '.join((d.get('nom') or '').split())[:40] or 'Client', texte=texte))
        db.session.commit()
    liste = (VideoCommentaire.query.filter_by(article_id=a.id, masque=False).order_by(VideoCommentaire.id.desc()).limit(100).all())
    return jsonify(commentaires=[{'nom': c.nom, 'texte': c.texte, 'boutique': c.de_boutique,
                                  'date': c.date.strftime('%d/%m %H:%M')} for c in reversed(liste)])


@live_bp.route('/video/<int:article_id>/panier', methods=['POST'])
def video_panier(article_id):
    """Commander depuis le fil : le panier se remplit dans la boutique de la vidéo."""
    import client_routes
    a = _article(article_id)
    session['last_boutique_id'] = a.boutique_id
    session.pop('live_id', None)
    return client_routes.ajouter_panier()


@live_bp.route('/video/<int:article_id>/signaler', methods=['POST'])
def video_signaler(article_id):
    a = _article(article_id)
    d = request.get_json(silent=True) or {}
    details = f"Vidéo de l'article n°{a.numero} « {a.nom} ». " + (d.get('details') or '')
    s, erreur = moderation.signaler('boutique', a.boutique, d.get('motif'), details, cle=_cle_spectateur())
    return jsonify(success=not erreur, message=erreur or 'Merci, votre signalement a été envoyé.'), (400 if erreur else 200)


# ---------- Côté boutique : mes vidéos (j'aime, commentaires) ----------
@boutique_bp.route('/lives/videos')
@login_required
def mes_videos():
    b = boutique_connectee()
    arts = (Article.query.filter(Article.boutique_id == b.id, Article.archive.is_(False), Article.video_url.isnot(None))
            .order_by(Article.created_at.desc()).all())
    stats = {a.id: {'likes': VideoLike.query.filter_by(article_id=a.id).count(),
                    'commentaires': VideoCommentaire.query.filter_by(article_id=a.id).order_by(VideoCommentaire.id.desc()).limit(30).all()}
             for a in arts}
    return render_template('boutique/mes_videos.html', arts=arts, stats=stats, nom_appli=lives.NOM_APPLI)


@boutique_bp.route('/lives/videos/commentaire/<int:commentaire_id>/masquer', methods=['POST'])
@login_required
def video_commentaire_masquer(commentaire_id):
    c = VideoCommentaire.query.filter_by(id=commentaire_id, boutique_id=boutique_connectee().id).first_or_404()
    c.masque = not c.masque
    db.session.commit()
    return jsonify(masque=c.masque)
