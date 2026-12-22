// static/alerte_stock.js — « Vous avez mis 15 000 pièces en stock, c'est bien ça ? »
// Avant d'enregistrer, on demande confirmation si une quantité paraît anormale :
// plus de SEUIL pièces, ou une quantité égale au prix (le prix tapé dans la case du stock).
(function () {
    var SEUIL = 1000;
    var CHAMPS = 'input[name="stock"], input[name^="vs::"], input[name="quantite"], input[name^="compte_"]';
    var nb = function (v) { return parseFloat(String(v || '').replace(/\s/g, '').replace(',', '.')); };
    var fmt = function (n) { return Math.round(n).toLocaleString('fr-FR').replace(/\s/g, ' '); };

    // Renvoie le message à confirmer, ou '' si tout paraît normal.
    // quantites : [{q, nom}] ; prix : prix de vente de l'article (facultatif)
    function verifier(quantites, prix) {
        var douteux = [];
        quantites.forEach(function (x) {
            var q = nb(x.q);
            if (!(q > 0)) return;
            var p = nb(x.prix != null ? x.prix : prix);
            if (q > SEUIL) douteux.push('• ' + (x.nom ? x.nom + ' : ' : '') + fmt(q) + ' pièces');
            else if (p >= 100 && q === p) douteux.push('• ' + (x.nom ? x.nom + ' : ' : '') + fmt(q) + ' pièces (le même nombre que le prix, ' + fmt(p) + ' F)');
        });
        if (!douteux.length) return '';
        return 'Attention, quantité inhabituelle :\n' + douteux.join('\n')
            + '\n\nAvez-vous tapé le prix dans la case du stock ?\nOK = c’est bien la bonne quantité · Annuler = je corrige';
    }
    window.AlerteStock = { verifier: verifier, SEUIL: SEUIL };

    function nomLigne(input) {
        var l = input.closest('[data-item]');
        var v = input.closest('label');
        var nom = l ? l.dataset.item : '';
        var detail = v && v.querySelector('span') ? ' ' + v.querySelector('span').textContent.trim() : '';
        return (nom + detail).trim().slice(0, 50);
    }
    document.querySelectorAll('form').forEach(function (form) {
        form.addEventListener('submit', function (e) {
            if (!form.querySelector(CHAMPS)) return;            // champs de variantes ajoutés après le chargement : vérifiés ici
            var prixForm = form.querySelector('input[name="prix"]');
            var quantites = [].map.call(form.querySelectorAll(CHAMPS), function (i) {
                return { q: i.value, nom: form.querySelectorAll(CHAMPS).length > 1 ? nomLigne(i) : '',
                         prix: i.dataset.prix || null, defaut: i.defaultValue };
            }).filter(function (x) { return x.q !== x.defaut || !x.defaut; });   // seulement ce qui a été tapé
            var m = verifier(quantites, prixForm ? prixForm.value : null);
            if (m && !confirm(m)) { e.preventDefault(); e.stopImmediatePropagation(); }
        }, true);
    });
})();
