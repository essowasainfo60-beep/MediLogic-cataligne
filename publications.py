"""Fil LivraLive façon TikTok : vidéos d'articles + publications libres des boutiques (photos, vidéos, comédies…).

Chaque élément du fil a un type : 'a' (vidéo d'un article) ou 'p' (publication). On aime, on commente, on met en
favori, on partage, on signale, et on commande l'article lié sans quitter le fil. Seules les boutiques publient
(module « Lives (LivraLive) »), depuis Lives → Mes publications."""
from datetime import datetime, timedelta

from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import login_required

import lives
import lives_social
import messages_whatsapp as msg
import moderation
import modules_boutique
import notifications
import stock
import videos as videos_mod
from boutique_routes import boutique_bp, boutique_connectee, GESTION
from live_routes import live_bp, _cle_spectateur
from models import (db, Article, Boutique, Favori, Publication, PublicationCommentaire, PublicationLike, Video,
                    VideoCommentaire, VideoLike, AbonnementNouveautes)
from utils import enregistrer_photos, supprimer_photo_stockee

PAUSE = timedelta(seconds=3)
NOTIF_ECART = timedelta(hours=3)        # au plus une notification « nouvelle publication » toutes les 3 h par boutique
PHOTOS_MAX = 10
_PAGES = {'mes_publications', 'publier', 'publication_supprimer', 'publication_commentaire_masquer'}
GESTION.update(_PAGES)
modules_boutique.MODULES['live'][2].update(_PAGES)


# ---------- Visibilité ----------
def boutique_visible(b, cache=None):
    if cache is not None and b.id in cache:
        return cache[b.id]
    ok = bool(b.active and 'live' in modules_boutique.actifs(b) and not moderation.compte_bloque(b))
    if cache is not None:
        cache[b.id] = ok
    return ok


def _article_commandable(a):
    return a and not a.archive and a.en_ligne and boutique_visible(a.boutique)


def _cible(k, cible_id):
    """L'élément du fil (article à vidéo ou publication) et sa boutique, sinon 404."""
    if k == 'a':
        a = db.session.get(Article, cible_id)
        if not _article_commandable(a):
            abort(404)
        return a, a.boutique
    if k == 'p':
        p = db.session.get(Publication, cible_id)
        if not p or p.masque or not boutique_visible(p.boutique):
            abort(404)
        return p, p.boutique
    abort(404)


def _compter(col, ids):
    if not ids:
        return {}
    return dict(db.session.query(col, db.func.count()).filter(col.in_(ids)).group_by(col).all())


def _miens(col, ids, cle, colcle):
    if not ids or not cle:
        return set()
    return {r[0] for r in db.session.query(col).filter(col.in_(ids), colcle == cle)}


def _fav_compte(k, ids):
    if not ids:
        return {}
    return dict(db.session.query(Favori.cible_id, db.func.count()).filter(Favori.type == k, Favori.cible_id.in_(ids))
                .group_by(Favori.cible_id).all())


def _fav_miens(k, ids, cle):
    if not ids or not cle:
        return set()
    return {r[0] for r in db.session.query(Favori.cible_id).filter(Favori.type == k, Favori.cible_id.in_(ids), Favori.cle == cle)}


def _info_article(a, reserves):
    if not a:
        return None
    f = lives.fiche_article(a, reserves)
    return {'id': a.id, 'numero': a.numero, 'nom': a.nom, 'prix': a.prix, 'options': f['options'], 'epuise': f['epuise']}


# ---------- Le fil ----------
def elements_du_fil(cle, boutique_id=None, limite=120):
    """Articles à vidéo + publications visibles, les plus récents d'abord."""
    cache = {}
    qa = Article.query.filter(Article.video_url.isnot(None), Article.archive.is_(False), Article.en_ligne.is_(True))
    qp = Publication.query.filter(Publication.masque.is_(False))
    if boutique_id:
        qa, qp = qa.filter(Article.boutique_id == boutique_id), qp.filter(Publication.boutique_id == boutique_id)
    arts = [a for a in qa.order_by(Article.created_at.desc()).limit(300).all() if boutique_visible(a.boutique, cache)]
    pubs = [p for p in qp.order_by(Publication.created_at.desc()).limit(300).all() if boutique_visible(p.boutique, cache)]
    tous = sorted([('a', a, a.created_at) for a in arts] + [('p', p, p.created_at) for p in pubs],
                  key=lambda t: t[2] or datetime.min, reverse=True)[:limite]
    ia = [o.id for k, o, _ in tous if k == 'a']
    ip = [o.id for k, o, _ in tous if k == 'p']
    likes = {'a': _compter(VideoLike.article_id, ia), 'p': _compter(PublicationLike.publication_id, ip)}
    aimes = {'a': _miens(VideoLike.article_id, ia, cle, VideoLike.cle), 'p': _miens(PublicationLike.publication_id, ip, cle, PublicationLike.cle)}
    coms = {'a': dict(db.session.query(VideoCommentaire.article_id, db.func.count()).filter(
                VideoCommentaire.article_id.in_(ia or [0]), VideoCommentaire.masque.is_(False)).group_by(VideoCommentaire.article_id).all()),
            'p': dict(db.session.query(PublicationCommentaire.publication_id, db.func.count()).filter(
                PublicationCommentaire.publication_id.in_(ip or [0]), PublicationCommentaire.masque.is_(False))
                .group_by(PublicationCommentaire.publication_id).all())}
    favs = {'a': _fav_compte('a', ia), 'p': _fav_compte('p', ip)}
    mes_favs = {'a': _fav_miens('a', ia, cle), 'p': _fav_miens('p', ip, cle)}
    suivies = {b.id for b in lives_social.boutiques_suivies(cle)}
    reserves, infos_b, sortie = {}, {}, []
    for k, o, date in tous:
        b = o.boutique
        if b.id not in infos_b:
            infos_b[b.id] = {'boutique_id': b.id, 'boutique': b.nom_boutique, 'logo': b.logo_url,
                             'whatsapp': msg.numero_wa(b.whatsapp) if b.whatsapp else None,
                             'certifie': bool(__import__('abonnement').certifie(b)), 'suivi': b.id in suivies,
                             'suivre_url': url_for('live.suivre', boutique_id=b.id),
                             'profil': url_for('live.profil', boutique_id=b.id)}
        if b.id not in reserves:
            reserves[b.id] = stock.reserves(b.id)
        if k == 'a':
            art, texte, video, photos, partages = o, o.description or '', o.video_url, [], None
        else:
            art = o.article if o.article and _article_commandable(o.article) else None
            texte, video, photos, partages = o.legende or '', o.video_url, [p for p in (o.photos_urls or []) if p], o.partages
        e = dict(infos_b[b.id])
        e.update({'k': k, 'id': o.id, 'ref': f'{k}{o.id}', 'texte': texte[:500], 'video': video, 'photos': photos,
                  'article': _info_article(art, reserves[b.id]), 'likes': likes[k].get(o.id, 0), 'aime': o.id in aimes[k],
                  'commentaires': coms[k].get(o.id, 0), 'favoris': favs[k].get(o.id, 0), 'favori': o.id in mes_favs[k],
                  'partages': partages, 'date': (date or datetime.utcnow()).strftime('%d/%m'),
                  'lien': url_for('live.videos', depart=f'{k}{o.id}', _external=True)})
        sortie.append(e)
    return sortie


@live_bp.route('/videos')
def videos():
    """Le fil « Pour toi » (toutes les boutiques) et « Suivis » (boutiques suivies), comme TikTok."""
    cle = _cle_spectateur()
    elements = elements_du_fil(cle, request.args.get('boutique', type=int))
    depart = request.args.get('depart') or ''
    if depart.isdigit():                      # anciens liens : ?depart=<id d'article>
        depart = 'a' + depart
    if depart:
        elements.sort(key=lambda e: e['ref'] != depart)
    return render_template('live/videos.html', elements=elements, nom_appli=lives.NOM_APPLI, motifs=moderation.MOTIFS,
                           cle_push=notifications.cles_vapid()[0], depart=depart,
                           boutique_filtre=request.args.get('boutique', type=int))


@live_bp.route('/f/<k>/<int:cible_id>/aimer', methods=['POST'])
def fil_aimer(k, cible_id):
    o, _ = _cible(k, cible_id)
    cle = _cle_spectateur()
    modele, col = (VideoLike, VideoLike.article_id) if k == 'a' else (PublicationLike, PublicationLike.publication_id)
    like = modele.query.filter(col == o.id, modele.cle == cle).first()
    if like:
        db.session.delete(like)
    else:
        db.session.add(modele(cle=cle, **({'article_id': o.id} if k == 'a' else {'publication_id': o.id})))
    db.session.commit()
    return jsonify(aime=not like, likes=modele.query.filter(col == o.id).count())


@live_bp.route('/f/<k>/<int:cible_id>/favori', methods=['POST'])
def fil_favori(k, cible_id):
    o, _ = _cible(k, cible_id)
    cle = _cle_spectateur()
    f = Favori.query.filter_by(type=k, cible_id=o.id, cle=cle).first()
    if f:
        db.session.delete(f)
    else:
        db.session.add(Favori(type=k, cible_id=o.id, cle=cle))
    db.session.commit()
    return jsonify(favori=not f, favoris=Favori.query.filter_by(type=k, cible_id=o.id).count())


@live_bp.route('/f/<k>/<int:cible_id>/partage', methods=['POST'])
def fil_partage(k, cible_id):
    o, _ = _cible(k, cible_id)
    if k == 'p':
        o.partages = (o.partages or 0) + 1
        db.session.commit()
        return jsonify(partages=o.partages)
    return jsonify(partages=None)


@live_bp.route('/f/<k>/<int:cible_id>/commentaires', methods=['GET', 'POST'])
def fil_commentaires(k, cible_id):
    o, b = _cible(k, cible_id)
    modele, col = (VideoCommentaire, VideoCommentaire.article_id) if k == 'a' else (PublicationCommentaire, PublicationCommentaire.publication_id)
    if request.method == 'POST':
        cle = _cle_spectateur()
        d = request.get_json(silent=True) or {}
        texte = ' '.join((d.get('texte') or '').split())[:300]
        if not texte:
            return jsonify(success=False, message='Message vide'), 400
        if cle in (b.spectateurs_bloques or []):
            return jsonify(success=False, message='La boutique a bloqué vos commentaires.'), 400
        refus = moderation.commentaire_refuse(texte)
        if refus:
            return jsonify(success=False, message=refus), 400
        dernier = modele.query.filter(col == o.id, modele.cle == cle).order_by(modele.id.desc()).first()
        if dernier and datetime.utcnow() - dernier.date < PAUSE:
            return jsonify(success=False, message='Doucement 🙂 : attendez quelques secondes'), 400
        db.session.add(modele(boutique_id=b.id, cle=cle, nom=' '.join((d.get('nom') or '').split())[:40] or 'Client', texte=texte,
                              **({'article_id': o.id} if k == 'a' else {'publication_id': o.id})))
        db.session.commit()
    liste = modele.query.filter(col == o.id, modele.masque.is_(False)).order_by(modele.id.desc()).limit(100).all()
    return jsonify(commentaires=[{'nom': c.nom, 'texte': c.texte, 'boutique': c.de_boutique,
                                  'date': c.date.strftime('%d/%m %H:%M')} for c in reversed(liste)])


@live_bp.route('/f/<k>/<int:cible_id>/signaler', methods=['POST'])
def fil_signaler(k, cible_id):
    o, b = _cible(k, cible_id)
    d = request.get_json(silent=True) or {}
    quoi = (f"Vidéo de l'article n°{o.numero} « {o.nom} ». " if k == 'a'
            else f"Publication n°{o.id} : « {(o.legende or '')[:120]} ». ")
    s, erreur = moderation.signaler('boutique', b, d.get('motif'), quoi + (d.get('details') or ''), cle=_cle_spectateur())
    return jsonify(success=not erreur, message=erreur or 'Merci, votre signalement a été envoyé.'), (400 if erreur else 200)


@live_bp.route('/f/article/<int:article_id>/panier', methods=['POST'])
def fil_panier(article_id):
    """Commander depuis le fil : le panier se remplit dans la boutique de l'article."""
    import client_routes
    a = db.session.get(Article, article_id)
    if not _article_commandable(a):
        abort(404)
    session['last_boutique_id'] = a.boutique_id
    session.pop('live_id', None)
    return client_routes.ajouter_panier()


# ---------- Côté boutique : publier ----------
def _ma_publication(pub_id):
    return Publication.query.filter_by(id=pub_id, boutique_id=boutique_connectee().id).first_or_404()


@boutique_bp.route('/lives/publications')
@login_required
def mes_publications():
    b = boutique_connectee()
    pubs = Publication.query.filter_by(boutique_id=b.id).order_by(Publication.created_at.desc()).all()
    ids = [p.id for p in pubs]
    stats = {p.id: {'likes': PublicationLike.query.filter_by(publication_id=p.id).count(),
                    'favoris': Favori.query.filter_by(type='p', cible_id=p.id).count(),
                    'commentaires': PublicationCommentaire.query.filter_by(publication_id=p.id)
                    .order_by(PublicationCommentaire.id.desc()).limit(30).all()} for p in pubs} if ids else {}
    arts = (Article.query.filter_by(boutique_id=b.id, archive=False, en_ligne=True).order_by(Article.numero.desc()).all())
    return render_template('boutique/publications.html', pubs=pubs, stats=stats, arts=arts, nom_appli=lives.NOM_APPLI,
                           duree_max=videos_mod.DUREE_MAX, photos_max=PHOTOS_MAX)


@boutique_bp.route('/lives/publications', methods=['POST'])
@login_required
def publier():
    b = boutique_connectee()
    legende = (request.form.get('legende') or '').replace('\r', '').strip()[:500]
    if legende and moderation.commentaire_refuse(legende):
        flash('Texte refusé : ' + moderation.commentaire_refuse(legende), 'danger')
        return redirect(url_for('boutique.mes_publications'))
    video = None
    if request.form.get('video_id'):
        try:
            video = Video.query.filter_by(id=int(request.form['video_id']), boutique_id=b.id).first()
        except ValueError:
            video = None
    fichiers = [f for f in request.files.getlist('photos') if f and f.filename][:PHOTOS_MAX]
    photos, echecs = enregistrer_photos(fichiers, b.id) if fichiers and not video else ([], 0)
    if not video and not photos:
        flash('Ajoutez une vidéo ou au moins une photo.', 'danger')
        return redirect(url_for('boutique.mes_publications'))
    article = None
    if request.form.get('article_id'):
        article = Article.query.filter_by(id=request.form.get('article_id', type=int), boutique_id=b.id, archive=False).first()
    derniere = Publication.query.filter_by(boutique_id=b.id).order_by(Publication.created_at.desc()).first()
    p = Publication(boutique_id=b.id, legende=legende or None, video_url=videos_mod.url(video) if video else None,
                    photos_urls=photos or None, article_id=article.id if article else None)
    db.session.add(p)
    db.session.flush()
    if video:
        video.publication_id = p.id
    db.session.commit()
    # Les abonnés sont prévenus (pas plus d'une fois toutes les 3 heures)
    if not derniere or datetime.utcnow() - derniere.created_at > NOTIF_ECART:
        try:
            abonnes = AbonnementNouveautes.query.filter(AbonnementNouveautes.boutique_id == b.id,
                                                        AbonnementNouveautes.endpoint.isnot(None)).all()
            notifications.envoyer_abonnes(abonnes, f'{b.nom_boutique} a publié', (legende or 'Nouvelle publication')[:120],
                                          url_for('live.videos', depart=f'p{p.id}'), f'pub-{b.id}', doux=True)
        except Exception:
            pass
    flash('Publié ! Votre publication est dans le fil ' + lives.NOM_APPLI + '.', 'success')
    if echecs:
        flash(f'{echecs} fichier(s) ignoré(s) : ce ne sont pas des images valides', 'warning')
    return redirect(url_for('boutique.mes_publications'))


@boutique_bp.route('/lives/publications/<int:pub_id>/supprimer', methods=['POST'])
@login_required
def publication_supprimer(pub_id):
    p = _ma_publication(pub_id)
    if p.video_url:
        v = videos_mod.de_url(p.video_url, p.boutique_id)
        if v:
            db.session.delete(v)
    for url in p.photos_urls or []:
        supprimer_photo_stockee(url, p.boutique_id)
    Favori.query.filter_by(type='p', cible_id=p.id).delete()
    PublicationLike.query.filter_by(publication_id=p.id).delete()
    PublicationCommentaire.query.filter_by(publication_id=p.id).delete()
    db.session.delete(p)
    db.session.commit()
    flash('Publication supprimée', 'success')
    return redirect(url_for('boutique.mes_publications'))


@boutique_bp.route('/lives/publications/commentaire/<int:commentaire_id>/masquer', methods=['POST'])
@login_required
def publication_commentaire_masquer(commentaire_id):
    c = PublicationCommentaire.query.filter_by(id=commentaire_id, boutique_id=boutique_connectee().id).first_or_404()
    c.masque = not c.masque
    db.session.commit()
    return jsonify(masque=c.masque)
