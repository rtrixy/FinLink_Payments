# FinLink Payments — Dashboard Power BI & Mesures DAX
**Auteur : Rudy TRIPIER**

Ce notebook documente la construction du dashboard Power BI : modèle de données,
mesures DAX (avec leur utilité et leur usage), et plan des pages.
Chaque mesure est à créer dans Power BI via **Modélisation > Nouvelle mesure**
(copier-coller le bloc DAX tel quel).

> Convention : toutes les mesures sont rangées dans une table de mesures dédiée
> (Accueil > Entrer des données > table vide nommée `_Mesures`) — bonne pratique
> de lisibilité du modèle.


## 0. Modèle de données

### Tables à charger (connecteur Google BigQuery → dataset `dbt_FinLink`)

| Table | Rôle | Pourquoi |
|---|---|---|
| `fact_transactions` | Faits (50 000 lignes) | Granularité transaction : indispensable pour les taux, le géo, le temporel |
| `fact_litiges` | Faits (1 489 lignes) | Granularité litige : coûts, délais, issues (axe 3) |
| `dim_clients` | Dimension | Axes d'analyse : segment, quartile ancienneté, risque historique |
| `dim_geolocation` | Dimension | Axes d'analyse : pays, ville, VPN, risque pays |
| `dim_date` | Dimension | Axe temporel commun aux deux facts |
| `mart_analyse_risque` | Option | Table « Top clients à risque » (page 2) — sans relation |

**Ne pas charger** : les stagings (couche technique) ni `mart_analyse_litige`
(redondant avec `fact_litiges` côté Power BI).

### Préparation (Power Query)
1. Dans `fact_transactions` : **Ajouter une colonne > Colonne personnalisée** →
   `date_tx = Date.From([date_heure])` (type Date). Nécessaire pour relier `dim_date`
   (on ne relie jamais un timestamp à une table de dates).
2. **Masquer** dans les facts les colonnes dupliquées des dimensions
   (`segment_client`, `pays`, `ville`, etc. présentes dans `fact_transactions`) :
   clic droit > Masquer. On les garde pour d'éventuels contrôles, mais les axes
   d'analyse doivent venir des **dims** — sinon les slicers seraient ambigus.
   *Exception : dans `fact_litiges`, on garde visibles `risque_pays`, `proxy_vpn_detecte`,
   `pays`, `ville` (pas de relation vers `dim_geolocation`, voir ci-dessous).*

### Relations (vue Modèle)

| De (côté *) | Vers (côté 1) | Cardinalité |
|---|---|---|
| `fact_transactions[client_id]` | `dim_clients[client_id]` | * → 1 |
| `fact_transactions[ip_id]` | `dim_geolocation[ip_id]` | * → 1 |
| `fact_transactions[date_tx]` | `dim_date[date_id]` | * → 1 |
| `fact_litiges[client_id]` | `dim_clients[client_id]` | * → 1 |
| `fact_litiges[date_litige]` | `dim_date[date_id]` | * → 1 |

`fact_litiges` n'a **pas** de relation vers `dim_geolocation` (il ne porte pas d'`ip_id`) :
ses attributs géo sont dénormalisés dans la table — on filtre directement dessus en DAX.

Enfin : **Marquer `dim_date` comme table de dates** (Outils de table > Marquer comme
table de dates > colonne `date_id`) — requis pour la time intelligence.


## 1. Mesures de base

Les fondations : tout le reste s'appuie dessus. `DIVIDE` est systématiquement
préféré à `/` car il gère la division par zéro sans erreur.


### Nb Transactions
**Utilité** : volume total de transactions dans le contexte de filtre courant.
**Usage** : carte KPI (page 1), dénominateur de tous les taux.
```dax
Nb Transactions = COUNTROWS(fact_transactions)
```


### Montant Total Tx €
**Utilité** : volume d'affaires traité.
**Usage** : carte KPI page 1. Format : devise €, 0 décimale.
```dax
Montant Total Tx € = SUM(fact_transactions[montant_eur])
```


### Nb Litiges
**Utilité** : volume de litiges dans le contexte courant.
**Usage** : carte KPI, numérateur des taux d'interception (axe 2).
```dax
Nb Litiges = COUNTROWS(fact_litiges)
```


### Coût Total Litiges €
**Utilité** : répond directement à l'axe 3 Q1 — « coût total annuel pour FinLink ».
Les données couvrant ~12 mois, le total = le coût annuel.
**Usage** : carte KPI majeure (pages 1 et 4). Format : devise €.
```dax
Coût Total Litiges € = SUM(fact_litiges[montant_concerne_eur])
```


### Nb Tx avec Litige & Taux Litige %
**Utilité** : LE ratio central du projet (axe 1 Q1). Grâce au flag `a_genere_litige`
ajouté dans dbt, le taux se calcule entièrement dans `fact_transactions` : il réagit
donc à **tous** les axes du modèle (segment, device, pays, quartile, date...).
**Usage** : partout — barres par segment, par device, par pays. Format : %, 2 décimales.
```dax
Nb Tx avec Litige = CALCULATE([Nb Transactions], fact_transactions[a_genere_litige] = TRUE())
```
```dax
Taux Litige % = DIVIDE([Nb Tx avec Litige], [Nb Transactions])
```


## 2. Page 1 — Vue d'ensemble (KPI exécutifs)

**Objectif** : en 5 secondes, la direction voit l'ampleur du problème.

| Visuel | Contenu |
|---|---|
| 5 cartes KPI | `Nb Transactions`, `Montant Total Tx €`, `Nb Litiges`, `Taux Litige %`, `Coût Total Litiges €` |
| Courbe | `Nb Litiges` et `Coût Total Litiges €` par `dim_date[annee]`/`[mois]` (double axe) |
| Anneau | `Nb Litiges` par `fact_litiges[issue]` (favorable / défavorable / en cours) |
| Segments (slicers) | `dim_date[annee]`, `dim_clients[segment_client]` |


### Coût Moyen par Litige €
**Utilité** : axe 1 Q1 — « montant moyen perdu par litige, par segment ».
**Usage** : barres par `dim_clients[segment_client]` (page 2), carte KPI page 4.
```dax
Coût Moyen par Litige € = DIVIDE([Coût Total Litiges €], [Nb Litiges])
```


## 3. Page 2 — Axe 1 : Risque client & dispositif

**Objectif** : quantifier le risque par segment, ancienneté, device.

| Visuel | Contenu | Question |
|---|---|---|
| Barres groupées | `Taux Litige %` + `Coût Moyen par Litige €` par `dim_clients[segment_client]` | 1.1 |
| 2 cartes KPI | `Coût Litiges Bronze+Silver €` vs `Coût Litiges Gold+Platinum €` | Objectif 1 de l'énoncé |
| Barres | `Taux Litige %` par `dim_clients[quartile_anciennete]` | 1.2 |
| Barres | `Taux Litige %` par `dim_clients[categorie_anciennete]` (lecture métier) | 1.2 |
| Matrice | `Taux Litige %` : lignes `device_type`, colonnes `segment_client` | 1.3 |
| Table | Top 20 `mart_analyse_risque` trié par `score_risque_global` | bonus |


### Coût Litiges Bronze+Silver € / Gold+Platinum €
**Utilité** : répond mot pour mot à l'objectif 1 de l'énoncé — « impact financier
précis (en EUR) des litiges générés par les segments Bronze et Silver par rapport
aux segments Gold et Platinum ». Le segment VIP (15 clients) est volontairement
hors des deux groupes : à mentionner à l'oral.
**Usage** : deux cartes KPI côte à côte + carte d'écart.
```dax
Coût Litiges Bronze+Silver € =
CALCULATE([Coût Total Litiges €], dim_clients[segment_client] IN {"Bronze", "Silver"})
```
```dax
Coût Litiges Gold+Platinum € =
CALCULATE([Coût Total Litiges €], dim_clients[segment_client] IN {"Gold", "Platinum"})
```
```dax
Écart Segments € = [Coût Litiges Bronze+Silver €] - [Coût Litiges Gold+Platinum €]
```
**Point oral clé** : Bronze/Silver dominent par **effet de volume** (majorité des clients),
pas par risque individuel supérieur — c'est le `Taux Litige %` par segment qui le prouve.


## 4. Page 3 — Axe 2 : Contrôles géographiques

**Objectif** : chiffrer le compromis blocage / volume pour l'équipe Risques.

| Visuel | Contenu | Question |
|---|---|---|
| 3 cartes KPI | `% Volume VPN`, `Taux Litige VPN %`, `% Coût Litiges via VPN` | 2.1 |
| Barres comparées | `Taux Litige %` par `dim_geolocation[proxy_vpn_detecte]` | 2.1 |
| 4 cartes KPI | `% Litiges Interceptés` vs `% Volume Bloqué` (scénarios Élevé seul / Élevé+Moyen) | 2.2 |
| Carte (map) | bulles `Nb Litiges` par `dim_geolocation[pays]` | 2.3 |
| Barres empilées | Top 10 `fact_litiges[ville]` par `Nb Litiges`, légende `risque_pays` | 2.3 |
| Matrice heatmap | `Taux Litige %` : lignes `pays`, colonnes `categorie_device` (mise en forme conditionnelle) | livrable |


### Mesures VPN (question 2.1)
**Utilité** : les trois chiffres demandés par l'énoncé — taux de litige des transactions
VPN, part du volume total, part du montant des litiges.
**Note technique** : les deux premières passent par `dim_geolocation` (reliée à
`fact_transactions`) ; la troisième filtre la colonne dénormalisée de `fact_litiges`
(pas de relation géo sur cette table).
```dax
Nb Tx VPN = CALCULATE([Nb Transactions], dim_geolocation[proxy_vpn_detecte] = TRUE())
```
```dax
% Volume VPN = DIVIDE([Nb Tx VPN], [Nb Transactions])
```
```dax
Taux Litige VPN % = CALCULATE([Taux Litige %], dim_geolocation[proxy_vpn_detecte] = TRUE())
```
```dax
Coût Litiges VPN € = CALCULATE([Coût Total Litiges €], fact_litiges[proxy_vpn_detecte] = TRUE())
```
```dax
% Coût Litiges via VPN = DIVIDE([Coût Litiges VPN €], [Coût Total Litiges €])
```


### Mesures d'interception (question 2.2)
**Utilité** : le cœur de la spécification du contrôle géographique. Pour chaque
scénario de blocage, deux chiffres en regard : le **bénéfice** (% des litiges qui
auraient été interceptés) et le **coût** (% du volume légitime bloqué = friction client).
C'est la présentation « compromis » que demande explicitement l'énoncé.
```dax
% Litiges Interceptés (Élevé) =
DIVIDE(
    CALCULATE([Nb Litiges], fact_litiges[risque_pays] IN {"eleve", "tres eleve"}),
    [Nb Litiges]
)
```
```dax
% Volume Bloqué (Élevé) =
DIVIDE(
    CALCULATE([Nb Transactions], dim_geolocation[risque_pays] IN {"eleve", "tres eleve"}),
    [Nb Transactions]
)
```
```dax
% Litiges Interceptés (Élevé+Moyen) =
DIVIDE(
    CALCULATE([Nb Litiges], fact_litiges[risque_pays] IN {"eleve", "tres eleve", "moyen"}),
    [Nb Litiges]
)
```
```dax
% Volume Bloqué (Élevé+Moyen) =
DIVIDE(
    CALCULATE([Nb Transactions], dim_geolocation[risque_pays] IN {"eleve", "tres eleve", "moyen"}),
    [Nb Transactions]
)
```
**Recommandation à en tirer** : le « seuil optimal » est le scénario où le ratio
litiges interceptés / volume bloqué est le plus favorable — à chiffrer dans le dossier.


## 5. Page 4 — Axe 3 : Litiges & Back-office

**Objectif** : coût, typologie (Pareto), délais et issues pour le back-office.

| Visuel | Contenu | Question |
|---|---|---|
| 3 cartes KPI | `Coût Total Litiges €`, `Coût Litiges Défavorables €`, `Délai Moyen Déclaration (j)` | 3.1 / 3.2 |
| Pareto | Barres `Coût Total Litiges €` par `type_litige` + courbe `% Cumul Coût (Pareto)` | 3.2 + livrable |
| Barres groupées | `Délai Moyen Déclaration (j)` par `type_litige`, légende `issue` | 3.2 |
| Anneau | `Coût Total Litiges €` par `issue` | 3.2 |
| Carte KPI | `Coût Litiges En Cours €` (= exposition financière non tranchée) | bonus |


### Mesures issues & délais
**Utilité** : 3.2 — délais et issues. **Honnêteté méthodologique à l'oral** : les données
ne contiennent pas de date de *résolution* ; `jours_apres_transaction` mesure le délai
de **déclaration**. On répond donc sur ce délai en le précisant — c'est une limite de
données, pas une erreur d'analyse.
```dax
Délai Moyen Déclaration (j) = AVERAGE(fact_litiges[jours_apres_transaction])
```
```dax
Nb Litiges Défavorables = CALCULATE([Nb Litiges], fact_litiges[est_defavorable] = TRUE())
```
```dax
% Litiges Défavorables = DIVIDE([Nb Litiges Défavorables], [Nb Litiges])
```
```dax
Coût Litiges Défavorables € = CALCULATE([Coût Total Litiges €], fact_litiges[est_defavorable] = TRUE())
```
```dax
Coût Litiges En Cours € = CALCULATE([Coût Total Litiges €], fact_litiges[est_en_cours] = TRUE())
```


### % Cumul Coût (Pareto)
**Utilité** : la courbe cumulative du Pareto des types de litiges (« 20 % des types
génèrent 80 % du coût »), demandée dans les livrables de l'énoncé.
**Comment ça marche** : pour le type de litige courant, on somme le coût de tous les
types dont le coût est ≥ au sien (donc lui + tous les plus gros), puis on divise par
le total global. `ALL(fact_litiges[type_litige])` retire le filtre du type courant
pour pouvoir « voir » les autres types.
**Usage** : visuel « Graphique en courbes et histogramme groupé » — barres =
`Coût Total Litiges €`, courbe = cette mesure, axe = `type_litige` trié par coût décroissant.
```dax
% Cumul Coût (Pareto) =
VAR TotalGlobal = CALCULATE([Coût Total Litiges €], ALL(fact_litiges[type_litige]))
VAR CoutCourant = [Coût Total Litiges €]
VAR Cumul =
    SUMX(
        FILTER(
            ALL(fact_litiges[type_litige]),
            [Coût Total Litiges €] >= CoutCourant
        ),
        [Coût Total Litiges €]
    )
RETURN DIVIDE(Cumul, TotalGlobal)
```


## 6. Récapitulatif : les 9 questions → où elles sont traitées

| # | Question de l'énoncé | Page | Mesures clés |
|---|---|---|---|
| 1.1 | Taux de litiges et coût moyen par segment | 2 | `Taux Litige %`, `Coût Moyen par Litige €` |
| 1.2 | Quartile de nouveaux clients le plus risqué | 2 | `Taux Litige %` × `quartile_anciennete` |
| 1.3 | Taux de litige par device | 2 | `Taux Litige %` × `device_type` |
| 2.1 | Impact VPN (taux, volume, % montant) | 3 | mesures VPN (×5) |
| 2.2 | % litiges interceptés par filtre pays risqué | 3 | mesures d'interception (×4) |
| 2.3 | Hotspots pays/villes | 3 | `Nb Litiges` × `pays`/`ville` |
| 3.1 | Coût total annuel | 1 & 4 | `Coût Total Litiges €` |
| 3.2 | Délais et litiges les plus fréquents | 4 | `Délai Moyen Déclaration (j)`, Pareto |
| 3.3 | Corrélations / préparation ML | — | Notebook Python (Top 5 + analyse critique) |

## 7. Finitions (10 minutes qui comptent pour le jury)
- **Formats** : € sans décimale pour les coûts, % à 2 décimales pour les taux.
- **Tri** : segments dans l'ordre Bronze → Silver → Gold → Platinum → VIP
  (colonne de tri dans `dim_clients` si besoin : Colonne > Trier par colonne).
- **Interactions** : vérifier que les slicers de la page 1 ne s'appliquent qu'à leur page
  (sinon Affichage > Synchroniser les segments).
- **Titres de visuels** : formuler en *réponse*, pas en *dimension* — « Les Bronze/Silver
  concentrent X % du coût des litiges » plutôt que « Coût par segment ».

