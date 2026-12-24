"""Historique des commandes et journal de caisse en PDF (A4 paysage), prêts à imprimer ou à envoyer sur WhatsApp."""
import io
from datetime import datetime
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from messages_whatsapp import fcfa

PAR_LIGNE = 12     # articles par ligne du tableau
BLEU = colors.HexColor('#0b1d35')
GRIS = colors.HexColor('#6b7280')
NORMAL = ParagraphStyle('normal', fontName='Helvetica', fontSize=8, leading=10)
GRAS = ParagraphStyle('gras', parent=NORMAL, fontName='Helvetica-Bold')
DROITE = ParagraphStyle('droite', parent=GRAS, alignment=2)
ENTETE = ParagraphStyle('entete', parent=GRAS, textColor=colors.white)
ENTETE_DROITE = ParagraphStyle('entete_droite', parent=ENTETE, alignment=2)
TITRE = ParagraphStyle('titre', fontName='Helvetica-Bold', fontSize=15, leading=19, textColor=BLEU)
SOUS_TITRE = ParagraphStyle('sous_titre', parent=NORMAL, fontSize=9, leading=12, textColor=GRIS)
RESUME = ParagraphStyle('resume', parent=NORMAL, fontSize=10, leading=14)


def _txt(valeur):
    """Texte sûr pour le PDF : sans emoji (absents de la police), balises neutralisées."""
    return escape(str(valeur or '').encode('cp1252', 'ignore').decode('cp1252').strip())


def _p(valeur, style=NORMAL):
    return Paragraph(_txt(valeur), style)


def _articles(commande):
    lignes = [f"{_txt(a['nom'])} <b>x{a['quantite']}</b>" for a in commande.articles_json or []]
    return [Paragraph(l, NORMAL) for l in lignes] or [_p('—')]


def _morceaux(texte, taille=200):
    """Longue liste d'articles coupée aux virgules, pour qu'une ligne ne dépasse jamais la page."""
    morceaux = ['']
    for nom in (texte or '').split(', '):
        if morceaux[-1] and len(morceaux[-1]) + len(nom) > taille:
            morceaux.append('')
        morceaux[-1] += (', ' if morceaux[-1] else '') + nom
    return morceaux


def _construire(titre, boutique, contenu):
    sortie = io.BytesIO()
    doc = SimpleDocTemplate(sortie, pagesize=landscape(A4), leftMargin=10 * mm, rightMargin=10 * mm,
                            topMargin=10 * mm, bottomMargin=14 * mm,
                            title=f'{titre} - {boutique.nom_boutique}', author='LivraPlus')
    edite = datetime.utcnow().strftime('%d/%m/%Y à %H:%M')

    def pied(canvas, d):
        canvas.saveState()
        canvas.setFont('Helvetica', 7.5)
        canvas.setFillColor(GRIS)
        canvas.drawString(10 * mm, 7 * mm, f'LivraPlus · édité le {edite}')
        canvas.drawRightString(landscape(A4)[0] - 10 * mm, 7 * mm, f'Page {d.page}')
        canvas.restoreState()

    doc.build(contenu, onFirstPage=pied, onLaterPages=pied)
    return sortie.getvalue()


def _tableau(lignes, largeurs_mm):
    tableau = LongTable(lignes, repeatRows=1, colWidths=[l * mm for l in largeurs_mm])
    tableau.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), BLEU), ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f5f7fa')]),
        ('LINEBELOW', (0, 0), (-1, -1), 0.4, colors.HexColor('#d1d5db')),
        ('LEFTPADDING', (0, 0), (-1, -1), 4), ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]))
    return tableau


def historique(boutique, commandes, resume, criteres):
    """criteres : lignes de texte décrivant la période et les filtres. Renvoie les octets du PDF."""
    contenu = [_p(boutique.nom_boutique, TITRE),
               _p('Historique des commandes et livraisons · ' + ' · '.join(criteres), SOUS_TITRE), Spacer(1, 3 * mm),
               Paragraph(f"<b>{resume['nombre']}</b> commande(s) · <b>{resume['livrees']}</b> livrée(s) · "
                         f"<b>{resume['en_livraison']}</b> en livraison · <b>{resume['annulees']}</b> annulée(s) · "
                         f"Montant livré : <b>{fcfa(resume['montant_livre'])}</b> "
                         f"(dont livraison {fcfa(resume['frais_livraison'])})", RESUME), Spacer(1, 3 * mm)]
    if not commandes:
        contenu.append(_p('Aucune commande pour ces critères.', RESUME))
    else:
        lignes = [[_p(t, ENTETE_DROITE if t == 'Total' else ENTETE) for t in
                   ('N°', 'Date', 'Client', 'Articles', 'Zone', 'Provenance', 'Total', 'Statut', 'Livreur')]]
        for c in commandes:
            livreur = c.livre_par_nom if c.statut in ('livree', 'retournee') else (c.livreur.nom if c.livreur else '—')
            articles = _articles(c)
            lignes.append([_p(c.numero, GRAS), _p(c.date_commande.strftime('%d/%m/%Y %H:%M')),
                           [_p(c.client_nom), _p(c.client_telephone)], articles[:PAR_LIGNE], _p(c.zone.nom if c.zone else '—'),
                           _p(c.source_libelle), _p(fcfa(c.total), DROITE), _p(c.statut_libelle), _p(livreur)])
            # Très longue commande : la suite sur d'autres lignes (une ligne ne peut pas dépasser la page)
            for i in range(PAR_LIGNE, len(articles), PAR_LIGNE):
                lignes.append([_p(f'{c.numero} (suite)'), '', '', articles[i:i + PAR_LIGNE], '', '', '', '', ''])
        contenu.append(_tableau(lignes, (12, 20, 39, 82, 26, 26, 27, 23, 22)))
    return _construire('Historique des commandes', boutique, contenu)


def journal_caisse(boutique, journal, articles, periode, entrees, sorties, solde):
    """articles : résultat de caisse.articles_des_mouvements. Renvoie les octets du PDF."""
    contenu = [_p(boutique.nom_boutique, TITRE), _p(f'Journal de caisse · {periode}', SOUS_TITRE), Spacer(1, 3 * mm),
               Paragraph(f"Entrées : <b>{fcfa(entrees)}</b> · Sorties : <b>{fcfa(sorties)}</b> · "
                         f"Différence sur la période : <b>{fcfa(entrees - sorties)}</b><br/>"
                         f"Disponible en caisse aujourd'hui : <b>{fcfa(solde)}</b>", RESUME), Spacer(1, 3 * mm)]
    if not journal:
        contenu.append(_p('Aucun mouvement sur cette période.', RESUME))
    else:
        lignes = [[_p('Date', ENTETE), _p('Type', ENTETE), _p('Libellé', ENTETE), _p('Articles', ENTETE),
                   _p('Par', ENTETE), _p('Entrée', ENTETE_DROITE), _p('Sortie', ENTETE_DROITE)]]
        for m in journal:
            noms = [_p((f'n°{n} : ' if n else '') + morceau)
                    for n, texte in articles.get(m.id, []) for morceau in _morceaux(texte)] or [_p('—')]
            lignes.append([_p(m.date.strftime('%d/%m/%Y %H:%M')), _p(m.type_libelle),
                           _p((f'{m.categorie} · ' if m.categorie else '') + (m.libelle or '')), noms[:PAR_LIGNE],
                           _p(m.par or '—'), _p(fcfa(m.montant) if m.montant > 0 else '', DROITE),
                           _p(fcfa(-m.montant) if m.montant < 0 else '', DROITE)])
            for i in range(PAR_LIGNE, len(noms), PAR_LIGNE):
                lignes.append(['', '', _p('(suite)'), noms[i:i + PAR_LIGNE], '', '', ''])
        contenu.append(_tableau(lignes, (20, 30, 72, 76, 27, 26, 26)))
    return _construire('Journal de caisse', boutique, contenu)
