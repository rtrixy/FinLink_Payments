from airflow import DAG
from airflow.operators.python import PythonOperator
from airflow.providers.google.common.hooks.base_google import GoogleBaseHook
from datetime import datetime
import pandas as pd
import re
import io
import gspread
from google.cloud import bigquery

# ─────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────
GCP_CONN_ID = 'finlink_to_bigquery'

SCOPES = [
    'https://www.googleapis.com/auth/spreadsheets.readonly',
    'https://www.googleapis.com/auth/drive.readonly',
    'https://www.googleapis.com/auth/bigquery'
]

SHEETS = {
    'base_crm_clients' : '<ID_GOOGLE_SHEET>',
    'ip_geolocation'   : '<ID_GOOGLE_SHEET>',
    'transactions'     : '<ID_GOOGLE_SHEET>',
    'logs_litiges'     : '<ID_GOOGLE_SHEET>',
}

BQ_PROJECT = '<ID_PROJET_GCP>'
BQ_DATASET = 'finlink_payments'

# ─────────────────────────────────────────
# CONVENTION DE SÉRIALISATION DES DATES (XCom)
# ─────────────────────────────────────────
# Les DataFrames transitent entre tâches via XCom au format JSON.
# Problème connu : to_json() par défaut sérialise les dates en epoch
# millisecondes ; read_json() les relit en int64, et le chargement
# BigQuery interprète ces entiers comme des MICROsecondes
# -> dates silencieusement fausses (≈ 1970).
# Solution : sérialisation ISO ('2025-05-30T12:41:04') partout,
# puis reconversion explicite et uniforme au chargement,
# pilotée par les deux dictionnaires ci-dessous.
DATE_COLUMNS = {          # -> type DATE dans BigQuery
    'base_crm_clients': ['date_inscription'],
    'logs_litiges'    : ['date_litige'],
    'transactions'    : [],
    'ip_geolocation'  : [],
}

TIMESTAMP_COLUMNS = {     # -> type TIMESTAMP dans BigQuery
    'transactions'    : ['date_heure'],
    'logs_litiges'    : ['date_transaction'],
    'base_crm_clients': [],
    'ip_geolocation'  : [],
}

# ─────────────────────────────────────────
# HELPER : CREDENTIALS DEPUIS AIRFLOW
# ─────────────────────────────────────────
def get_credentials():
    # La connexion GCP est gérée par Airflow (Admin > Connections) :
    # aucune clé de service en clair dans le code (bonne pratique sécurité / RGPD).
    hook = GoogleBaseHook(gcp_conn_id=GCP_CONN_ID)
    return hook.get_credentials()

# ─────────────────────────────────────────
# TÂCHE 1 : EXTRACTION GOOGLE SHEETS
# ─────────────────────────────────────────
def extraire_sheets(**context):
    creds  = get_credentials()
    client = gspread.authorize(creds)

    dataframes = {}
    for table, sheet_id in SHEETS.items():
        sheet = client.open_by_key(sheet_id).sheet1
        data  = sheet.get_all_records()
        df    = pd.DataFrame(data)
        dataframes[table] = df
        print(f'✅ {table} — {df.shape[0]} lignes × {df.shape[1]} col')

    # À ce stade les dates sont encore des chaînes brutes issues de Sheets :
    # la sérialisation JSON est sans risque.
    context['ti'].xcom_push(key='raw_data', value={
        k: v.to_json() for k, v in dataframes.items()
    })

# ─────────────────────────────────────────
# TÂCHE 2 : NETTOYAGE PYTHON
# ─────────────────────────────────────────
# Règle d'architecture du projet :
#   - Python (ici)  : corrections de FORMAT (types, encodages, libellés)
#   - dbt (staging) : corrections MÉTIER (ex : reconstruction de date_litige)
def nettoyer_donnees(**context):
    raw = context['ti'].xcom_pull(key='raw_data', task_ids='extraire_sheets')

    df_tx      = pd.read_json(io.StringIO(raw['transactions']))
    df_clients = pd.read_json(io.StringIO(raw['base_crm_clients']))
    df_geo     = pd.read_json(io.StringIO(raw['ip_geolocation']))
    df_litiges = pd.read_json(io.StringIO(raw['logs_litiges']))

    # ── Transactions ──────────────────────────────
    # Suppression colonne devise (valeur unique : EUR)
    # errors='ignore' -> idempotence : la tâche peut être rejouée sans planter
    df_tx = df_tx.drop(columns=['devise'], errors='ignore')

    # Conversion types
    # errors='coerce' : une valeur invalide devient NaT/NaN au lieu de faire
    # échouer tout le pipeline (robustesse) ; Int64 (nullable) tolère les NaN.
    df_tx['date_heure']   = pd.to_datetime(df_tx['date_heure'],  errors='coerce')
    df_tx['montant_eur']  = pd.to_numeric(df_tx['montant_eur'],  errors='coerce')
    df_tx['score_risque'] = pd.to_numeric(df_tx['score_risque'], errors='coerce').astype('Int64')

    # Contrôle qualité : plage de dates cohérente
    print('Transactions — min:', df_tx['date_heure'].min())
    print('Transactions — max:', df_tx['date_heure'].max())

    # ── Clients ───────────────────────────────────
    df_clients['date_inscription'] = pd.to_datetime(
        df_clients['date_inscription'], errors='coerce'
    ).dt.date

    df_clients['anciennete_jours']     = pd.to_numeric(df_clients['anciennete_jours'],     errors='coerce').astype('Int64')
    df_clients['nb_achats_historique'] = pd.to_numeric(df_clients['nb_achats_historique'], errors='coerce').astype('Int64')

    # Correction taux_litiges_pct (séparateur décimal Google Sheets)
    df_clients['taux_litiges_pct'] = (
        df_clients['taux_litiges_pct']
        .astype(str)
        .str.replace(',', '.')
        .astype(float)
    )

    # Gestion EXPLICITE des manquants et aberrants (traçabilité) :
    # - NaN  -> client conservé, taux imputé à 0 (absence d'historique de litige
    #           = l'information la plus neutre). Sans ce fillna, le filtre <= 100
    #           supprimerait silencieusement les NaN (NaN <= 100 vaut False).
    # - >100 -> impossible pour un pourcentage : lignes écartées.
    n_avant = len(df_clients)
    nb_nan  = df_clients['taux_litiges_pct'].isna().sum()
    df_clients['taux_litiges_pct'] = df_clients['taux_litiges_pct'].fillna(0)
    df_clients = df_clients[df_clients['taux_litiges_pct'] <= 100]
    print(f'taux_litiges_pct — NaN imputés à 0 : {nb_nan} | lignes écartées (>100%) : {n_avant - len(df_clients)}')
    print('taux_litiges_pct — min:', df_clients['taux_litiges_pct'].min())
    print('taux_litiges_pct — max:', df_clients['taux_litiges_pct'].max())

    # ── Géolocalisation ───────────────────────────
    # Contrôle format IPv4 (regex : 4 blocs de 1-3 chiffres)
    ip_pattern = re.compile(r'^(\d{1,3}\.){3}\d{1,3}$')
    ip_valides = df_geo['adresse_ip'].astype(str).str.match(ip_pattern)
    print('IP valides :', ip_valides.sum(), '/', len(df_geo))
    print('IP non conformes :', (~ip_valides).sum())

    # Normalisation risque_pays (minuscules, espaces propres)
    # NB : 4 modalités attendues, dont 'tres eleve' — la hiérarchisation
    # (faible < moyen < eleve < tres eleve) est appliquée côté dbt/Power BI.
    df_geo['risque_pays'] = (
        df_geo['risque_pays'].astype(str)
        .str.strip().str.lower()
        .str.replace(r'\s+', ' ', regex=True)
    )
    print('Modalités risque_pays :', sorted(df_geo['risque_pays'].unique()))

    # Conversion proxy_vpn_detecte string -> booléen
    # On trace les valeurs non reconnues par le mapping (devenues NaN) :
    # un format inattendu doit être VU, pas absorbé en silence.
    df_geo['proxy_vpn_detecte'] = (
        df_geo['proxy_vpn_detecte']
        .astype(str).str.strip().str.upper()
        .map({'TRUE': True, 'FALSE': False, '1': True, '0': False})
    )
    nb_non_mappes = df_geo['proxy_vpn_detecte'].isna().sum()
    print('proxy_vpn_detecte :', df_geo['proxy_vpn_detecte'].unique(),
          f'| valeurs non reconnues : {nb_non_mappes}')

    # ── Litiges ───────────────────────────────────
    # date_litige -> date pure (type DATE dans BigQuery)
    df_litiges['date_litige'] = pd.to_datetime(
        df_litiges['date_litige'], errors='coerce'
    ).dt.date

    # date_transaction -> timestamp (type TIMESTAMP dans BigQuery)
    df_litiges['date_transaction'] = pd.to_datetime(
        df_litiges['date_transaction'], errors='coerce'
    )

    df_litiges['montant_concerne_eur']    = pd.to_numeric(df_litiges['montant_concerne_eur'],    errors='coerce')
    df_litiges['jours_apres_transaction'] = pd.to_numeric(df_litiges['jours_apres_transaction'], errors='coerce').astype('Int64')

    # Contrôle de cohérence temporelle — DÉTECTION uniquement.
    # L'audit a montré que date_litige est corrompue sur 477 lignes
    # (dont 208 litiges « avant » leur transaction) et que
    # jours_apres_transaction est la source fiable.
    # La CORRECTION est appliquée dans le staging dbt :
    #   DATE_ADD(DATE(date_transaction), INTERVAL jours_apres_transaction DAY)
    incoherences = df_litiges[
        df_litiges['date_litige'] < df_litiges['date_transaction'].dt.date
    ]
    print(f'Litiges avant transaction : {len(incoherences)} (corrigés dans dbt — cf. stg_litiges)')

    # Passage à la tâche suivante.
    # date_format='iso' : les dates transitent en texte ISO non ambigu
    # (cf. convention de sérialisation en tête de fichier).
    context['ti'].xcom_push(key='clean_data', value={
        'transactions'    : df_tx.to_json(date_format='iso'),
        'base_crm_clients': df_clients.to_json(date_format='iso'),
        'ip_geolocation'  : df_geo.to_json(date_format='iso'),
        'logs_litiges'    : df_litiges.to_json(date_format='iso'),
    })

# ─────────────────────────────────────────
# TÂCHE 3 : CHARGEMENT BIGQUERY
# ─────────────────────────────────────────
def charger_bigquery(**context):
    clean  = context['ti'].xcom_pull(key='clean_data', task_ids='nettoyer_donnees')
    creds  = get_credentials()
    client = bigquery.Client(project=BQ_PROJECT, credentials=creds)

    # Schémas EXPLICITES : on ne laisse pas BigQuery deviner les types
    # (l'autodétection peut varier d'un run à l'autre ; un schéma figé
    # garantit la stabilité du modèle pour dbt et Power BI).
    schemas = {
        'transactions': [
            bigquery.SchemaField('transaction_id', 'STRING'),
            bigquery.SchemaField('client_id',      'STRING'),
            bigquery.SchemaField('ip_id',          'STRING'),
            bigquery.SchemaField('montant_eur',    'FLOAT'),
            bigquery.SchemaField('device_type',    'STRING'),
            bigquery.SchemaField('date_heure',     'TIMESTAMP'),
            bigquery.SchemaField('statut',         'STRING'),
            bigquery.SchemaField('score_risque',   'INTEGER'),
        ],
        'base_crm_clients': [
            bigquery.SchemaField('client_id',            'STRING'),
            bigquery.SchemaField('anciennete_jours',     'INTEGER'),
            bigquery.SchemaField('nb_achats_historique', 'INTEGER'),
            bigquery.SchemaField('taux_litiges_pct',     'FLOAT'),
            bigquery.SchemaField('segment_client',       'STRING'),
            bigquery.SchemaField('date_inscription',     'DATE'),
        ],
        'ip_geolocation': [
            bigquery.SchemaField('ip_id',             'STRING'),
            bigquery.SchemaField('adresse_ip',        'STRING'),
            bigquery.SchemaField('pays',              'STRING'),
            bigquery.SchemaField('ville',             'STRING'),
            bigquery.SchemaField('proxy_vpn_detecte', 'BOOLEAN'),
            bigquery.SchemaField('risque_pays',       'STRING'),
        ],
        'logs_litiges': [
            bigquery.SchemaField('litige_id',               'STRING'),
            bigquery.SchemaField('transaction_id',          'STRING'),
            bigquery.SchemaField('client_id',               'STRING'),
            bigquery.SchemaField('type_litige',             'STRING'),
            bigquery.SchemaField('montant_concerne_eur',    'FLOAT'),
            bigquery.SchemaField('date_litige',             'DATE'),
            bigquery.SchemaField('date_transaction',        'TIMESTAMP'),
            bigquery.SchemaField('issue',                   'STRING'),
            bigquery.SchemaField('jours_apres_transaction', 'INTEGER'),
        ],
    }

    for table, json_data in clean.items():
        # convert_dates=False : on désactive l'auto-détection de read_json
        # pour garder la main — TOUTES les reconversions de dates sont
        # explicites ci-dessous, pilotées par DATE_COLUMNS / TIMESTAMP_COLUMNS.
        df = pd.read_json(io.StringIO(json_data), convert_dates=False)

        # Reconversion uniforme des dates depuis l'ISO sérialisé en tâche 2
        for col in TIMESTAMP_COLUMNS.get(table, []):
            df[col] = pd.to_datetime(df[col], errors='coerce')           # -> TIMESTAMP
        for col in DATE_COLUMNS.get(table, []):
            df[col] = pd.to_datetime(df[col], errors='coerce').dt.date   # -> DATE

        table_ref  = f'{BQ_PROJECT}.{BQ_DATASET}.{table}'
        job_config = bigquery.LoadJobConfig(
            schema            = schemas[table],
            # WRITE_TRUNCATE : chaque run remplace intégralement la table
            # -> pipeline idempotent : rejouer un jour ne crée pas de doublons.
            write_disposition = 'WRITE_TRUNCATE',
        )
        job = client.load_table_from_dataframe(df, table_ref, job_config=job_config)
        job.result()
        print(f'✅ {table} chargée — {len(df)} lignes → {table_ref}')

# ─────────────────────────────────────────
# TÂCHE 4 : TRIGGER DBT RUN
# ─────────────────────────────────────────
def trigger_dbt(**context):
    print('ℹ️ DBT run non disponible sur cet environnement Airflow.')
    print('ℹ️ Le dbt run est déclenché manuellement depuis DBT Cloud.')
    print('ℹ️ En production, cette tâche appellerait l\'API DBT Cloud :')
    print('ℹ️ POST https://<HOTE_DBT_CLOUD>/api/v2/accounts/<ACCOUNT_ID>/jobs/{JOB_ID}/run/')

# ─────────────────────────────────────────
# DÉFINITION DU DAG
# ─────────────────────────────────────────
with DAG(
    dag_id='user_rudy_tripier_FinLink_Payments',
    description='ETL FinLink : Google Sheets → nettoyage Python → BigQuery → DBT',
    start_date=datetime(2024, 1, 1),
    schedule_interval='0 7 * * *',   # tous les jours à 7h00
    catchup=False,                   # pas de rattrapage des runs passés
    tags=['finlink', 'etl', 'bigquery', 'dbt'],
) as dag:

    t1_extraction = PythonOperator(
        task_id='extraire_sheets',
        python_callable=extraire_sheets,
    )

    t2_nettoyage = PythonOperator(
        task_id='nettoyer_donnees',
        python_callable=nettoyer_donnees,
    )

    t3_chargement = PythonOperator(
        task_id='charger_bigquery',
        python_callable=charger_bigquery,
    )

    t4_dbt = PythonOperator(
        task_id='trigger_dbt_run',
        python_callable=trigger_dbt,
    )

    # Ordre d'exécution : Extract → Clean → Load → Transform (dbt)
    t1_extraction >> t2_nettoyage >> t3_chargement >> t4_dbt
