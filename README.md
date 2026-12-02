<p align="center"><img src="assets/logo_finlink.jpeg" alt="FinLink Payments" width="220"></p>

# FinLink Payments : pipeline data et analyse du risque litiges

> **En bref** : ce projet met en place une chaîne complète, de Google Sheets jusqu'à Power BI, en passant par Airflow, BigQuery et dbt, pour mesurer le coût des litiges d'un prestataire de paiement. Les litiges coûtent **68 k€ par an, soit 1,22 % du CA approuvé**. Un modèle de scoring a aussi été testé, avec une conclusion assumée : les données actuelles ne permettent pas encore de prédire les litiges.

*Projet final de la formation Data Analyst & IA (La Capsule, juin 2026). L'entreprise et les données sont fictives, fournies dans le cadre du cas pratique.*

## Contexte
FinLink Payments est un prestataire de paiement en ligne. Ses équipes Risque et Back-office veulent comprendre :
1. **quels clients** génèrent des litiges et combien ils coûtent (segment CRM, ancienneté, appareil) ;
2. **quels contrôles géographiques** mettre en place (pays à risque, VPN/proxy) sans bloquer trop de volume ;
3. **comment se répartissent les litiges** (types, issues, délais de résolution) pour prioriser le back-office.

Les données couvrent 50 000 transactions, 5 000 clients, 3 000 adresses IP et 1 489 litiges (nov. 2024 à nov. 2025).

## Architecture
```
Google Sheets ──► Airflow (extraction + nettoyage technique) ──► BigQuery
                                                                   │
                                     dbt (staging ► modèle en étoile ► mart risque)
                                                                   │
                                     Power BI (4 pages)   ◄────────┘
                                     Notebook Python (audit, corrélations, ML)
```

| Étape | Outil | Contenu |
|---|---|---|
| Ingestion | **Airflow** ([`airflow/finlink_elt_dag.py`](airflow/finlink_elt_dag.py)) | DAG quotidien en 3 tâches : extraction des Google Sheets, nettoyage technique, chargement dans BigQuery |
| Transformation | **dbt** ([`models/`](models)) | 4 modèles de staging, un modèle en étoile (`fact_transactions`, `fact_litiges`, `dim_clients`, `dim_geolocation`, `dim_date`) et un mart `mart_analyse_risque` (1 ligne par client) |
| Qualité | **tests dbt** ([`models/schema.yml`](models/schema.yml)) | Unicité et non-nullité des clés, intégrité référentielle, valeurs acceptées |
| Restitution | **Power BI** ([`powerbi/`](powerbi)) | 4 pages : cockpit, risque client, risque géographique, analyse des litiges, avec les [mesures DAX documentées](powerbi/mesures_dax.md) |
| Analyse | **Python** ([`notebooks/`](notebooks/analyse_fraude_finlink.ipynb)) | Audit qualité, corrélations, Random Forest, K-Means |

## Points techniques notables
- **Dates de litiges corrompues** : 477 lignes avaient une date de litige incohérente, dont 208 litiges *antérieurs* à leur transaction. L'audit a montré que le champ `jours_apres_transaction` était fiable. La date est donc reconstruite dans le staging dbt, et la valeur d'origine est conservée pour la traçabilité.
- **Dates faussées par la sérialisation** : en transitant entre les tâches Airflow (XCom), les dates arrivaient dans BigQuery en 1970. J'ai corrigé le problème en imposant le format ISO de bout en bout, avec un typage explicite au chargement.
- **Aucune clé de service dans le code** : les identifiants GCP sont gérés par une connexion Airflow.

## Résultats
![Cockpit Power BI](reports/figures/powerbi_1_cockpit.png)

- **Taux de litiges : 2,98 %**. 46 % des litiges se terminent en défaveur de FinLink.
- **Coût réel : 68 k€ par an, soit 1,22 % du CA approuvé (5,57 M€)**. 60 % de ce coût vient de litiges commerciaux, 40 % de la fraude.
- **Le segment VIP a le taux de litiges le plus élevé** (environ 5 % contre 3 % en moyenne), avec le montant moyen par litige le plus haut. Ancienneté et type d'appareil ne font presque pas varier le risque.
- **6 % des transactions passent par un VPN ou un proxy.**

| Risque client | Risque géographique | Analyse des litiges |
|---|---|---|
| ![](reports/figures/powerbi_2_risque_client.png) | ![](reports/figures/powerbi_3_risque_geo.png) | ![](reports/figures/powerbi_4_litiges.png) |

### Machine learning : une conclusion honnête
- **Random Forest (prédiction d'un litige)** : AUC de 0,50. Avec les variables disponibles, le modèle ne fait pas mieux que le hasard. Les données manquent de signaux comportementaux (vélocité, habitudes de montant, horaires). J'en conclus qu'il faut enrichir les données avant d'envisager un scoring, plutôt que de présenter un modèle trompeur.
- **K-Means (segmentation clients)** : il isole un groupe de **402 clients avec 23 % de taux de litiges**, contre environ 2,5 % pour les autres. Ce groupe est plus utile à cibler qu'un segment CRM entier : viser les Bronze/Silver, qui concentrent le volume de litiges, génèrerait surtout des fausses alertes.

![Segmentation K-Means](reports/figures/ml_kmeans_clusters.png)

## Structure du dépôt
```
├── airflow/        # DAG d'ingestion (identifiants remplacés par des placeholders)
├── models/         # projet dbt : staging/ et marts/, sources et tests
├── notebooks/      # audit qualité, corrélations, Random Forest, K-Means
├── powerbi/        # export PDF du dashboard et documentation des mesures DAX
├── data/raw/       # les 4 sources CSV (données fictives)
├── reports/figures # graphiques et captures du dashboard
└── dbt_project.yml
```

## Lancer le notebook
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install pandas numpy matplotlib seaborn scikit-learn jupyter
jupyter notebook notebooks/analyse_fraude_finlink.ipynb
```
Le notebook lit `data/raw/` et écrit les fichiers nettoyés dans `data/clean/`.

## Stack
Airflow · Google BigQuery · dbt · Power BI (DAX) · Python (pandas, scikit-learn) · SQL

## Auteur
**Rudy Tripier**, analyste fraude et paiement, en reconversion data.
