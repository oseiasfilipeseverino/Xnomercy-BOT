"""
price_updater.py — Atualiza o cache de preços no PostgreSQL a cada 30 minutos.
Autossuficiente: não depende de db.py nem database.py.

Como usar no main.py do bot (já foi adicionado):
    from price_updater import start_price_updater
    asyncio.create_task(start_price_updater(bot))  # dentro do on_ready
"""

import asyncio
import contextlib
import os
import requests
import sys
import pg8000.dbapi
from urllib.parse import urlparse

# ── Conexão direta ao PostgreSQL (mesma lógica do database.py do bot) ─────────
def _get_conn():
    import socket
    url = urlparse(os.getenv('DATABASE_URL'))
    conn = pg8000.dbapi.connect(
        host=url.hostname, port=url.port or 5432,
        database=url.path[1:], user=url.username,
        password=url.password, ssl_context=True, timeout=15
    )
    # TCP_NODELAY: ver database.sem_nagle (este modulo nao importa database)
    try:
        conn._usock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception as e:
        print(f'[price_updater] TCP_NODELAY: {e!r}', file=sys.stderr)
    return conn


@contextlib.contextmanager
def _db():
    """Fecha a conexão SEMPRE, mesmo se a query levantar exceção.

    Antes as funções aqui faziam `conn = _get_conn() ... conn.close()` solto:
    qualquer erro no meio pulava o close e vazava a conexão. Como este módulo
    roda a cada 30min (e as funções de alerta rodam uma vez por alerta ativo),
    instabilidade do banco ia acumulando conexões abertas até o Postgres
    recusar novas — derrubando o bot inteiro junto.
    """
    conn = _get_conn()
    try:
        yield conn
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _init_table():
    """Cria a tabela prices_cache se não existir."""
    try:
        conn = _get_conn()
        c = conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS prices_cache (
            item_id    TEXT    NOT NULL,
            city       TEXT    NOT NULL,
            quality    INTEGER NOT NULL DEFAULT 1,
            sell_min   BIGINT  DEFAULT 0,
            sell_max   BIGINT  DEFAULT 0,
            buy_max    BIGINT  DEFAULT 0,
            date_sell  TEXT    DEFAULT '',
            updated_at TIMESTAMP DEFAULT NOW(),
            PRIMARY KEY (item_id, city, quality)
        )''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_pc_item ON prices_cache (item_id)')
        # Este ciclo regrava ~105 mil linhas a cada 30 min, e o updated_at muda
        # em todas. Com índice nele (idx_pc_upd), NENHUMA atualização podia ser
        # HOT: cada uma gravava nos 3 índices. Medido em 30/09: 159 milhões de
        # atualizações desde 23/08, 0 HOT, 124 GB de WAL em 38 dias — num volume
        # de 500 MB. O índice tinha sido usado 62 vezes no período (quem lê
        # filtra por item_id, que já tem índice). Sem ele e com folga na página
        # (fillfactor 80), a linha nova cabe na mesma página sem tocar índice.
        # Confere antes de mexer: DDL tranca a tabela mesmo quando não há nada
        # a fazer (ver test_migracao).
        #
        # O índice é procurado PELA TABELA (pg_index.indrelid) e removido pelo
        # nome com o schema. Pelo nome solto, 'idx_pc_upd' pode resolver pra
        # OUTRA tabela que não a 'prices_cache' daqui: foi assim que o teste com
        # tabela temporária, em 30/09, acabou removendo o índice da tabela real.
        c.execute("""SELECT (SELECT quote_ident(n.nspname) || '.' || quote_ident(i.relname)
                             FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid
                             JOIN pg_namespace n ON n.oid = i.relnamespace
                             WHERE x.indrelid = t.oid AND i.relname = 'idx_pc_upd'),
                            COALESCE('fillfactor=80' = ANY(t.reloptions), FALSE)
                     FROM pg_class t WHERE t.oid = 'prices_cache'::regclass""")
        idx_upd, ja_tem_folga = c.fetchone()
        if idx_upd:
            c.execute(f'DROP INDEX IF EXISTS {idx_upd}')
        if not ja_tem_folga:
            c.execute('ALTER TABLE prices_cache SET (fillfactor = 80)')
        # Fila de demanda: o site grava aqui os itens que precisou buscar ao vivo
        # na AODP (não estavam no prices_cache) — este updater os incorpora no
        # próximo ciclo, então o cache converge pro que a guild realmente consulta.
        c.execute('''CREATE TABLE IF NOT EXISTS price_demand (
            item_id      TEXT PRIMARY KEY,
            requested_at TIMESTAMP NOT NULL DEFAULT NOW(),
            hits         INTEGER NOT NULL DEFAULT 1
        )''')
        # Alertas de preço (/alerta_preco no Discord) — checados a cada ciclo de
        # 30min contra o prices_cache recém-atualizado; dispara UMA vez (active=False)
        # e avisa por DM, evitando spam repetido enquanto o preço continuar na faixa.
        c.execute('''CREATE TABLE IF NOT EXISTS price_alerts (
            id           SERIAL PRIMARY KEY,
            discord_id   TEXT NOT NULL,
            item_id      TEXT NOT NULL,
            quality      INTEGER NOT NULL DEFAULT 1,
            city         TEXT DEFAULT '',
            direction    TEXT NOT NULL,
            target_price BIGINT NOT NULL,
            active       BOOLEAN NOT NULL DEFAULT TRUE,
            created_at   TIMESTAMP DEFAULT NOW(),
            triggered_at TIMESTAMP
        )''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_pa_active ON price_alerts (item_id, active)')
        # Quando o ciclo conferiu cada item na AODP (ver _save_prices). O site
        # cria a mesma tabela: quem subir primeiro, cria.
        c.execute('''CREATE TABLE IF NOT EXISTS prices_scan (
            item_id    TEXT PRIMARY KEY,
            scanned_at TIMESTAMP NOT NULL DEFAULT NOW()
        )''')
        conn.commit()
        print('[price_updater] Tabela prices_cache pronta.')
    except Exception as e:
        print(f'[price_updater] Erro ao criar tabela: {e}', file=sys.stderr)
    finally:
        try: conn.close()
        except Exception: pass

_SQL_PRECOS_INICIO = '''INSERT INTO prices_cache
       (item_id, city, quality, sell_min, sell_max, buy_max, date_sell, updated_at)
       VALUES '''
_SQL_PRECOS_LINHA = '(%s,%s,%s,%s,%s,%s,%s,NOW())'   # só marcadores: os valores vão como parâmetros
_SQL_PRECOS_FIM = '''
       ON CONFLICT (item_id, city, quality) DO UPDATE SET
       sell_min=CASE WHEN EXCLUDED.sell_min>0 THEN EXCLUDED.sell_min ELSE prices_cache.sell_min END,
       sell_max=CASE WHEN EXCLUDED.sell_max>0 THEN EXCLUDED.sell_max ELSE prices_cache.sell_max END,
       buy_max=CASE WHEN EXCLUDED.buy_max>0 THEN EXCLUDED.buy_max ELSE prices_cache.buy_max END,
       date_sell=CASE WHEN EXCLUDED.sell_min>0 THEN EXCLUDED.date_sell ELSE prices_cache.date_sell END,
       updated_at=NOW()
       WHERE (EXCLUDED.sell_min>0 AND EXCLUDED.sell_min IS DISTINCT FROM prices_cache.sell_min)
          OR (EXCLUDED.sell_max>0 AND EXCLUDED.sell_max IS DISTINCT FROM prices_cache.sell_max)
          OR (EXCLUDED.buy_max>0 AND EXCLUDED.buy_max IS DISTINCT FROM prices_cache.buy_max)
          OR (EXCLUDED.sell_min>0 AND EXCLUDED.date_sell IS DISTINCT FROM prices_cache.date_sell)'''

# Itens conferidos neste chunk: o "ainda vale" do preço que não mudou (B-10b).
_SQL_SCAN_INICIO = 'INSERT INTO prices_scan (item_id, scanned_at) VALUES '
_SQL_SCAN_LINHA = '(%s,NOW())'
_SQL_SCAN_FIM = ' ON CONFLICT (item_id) DO UPDATE SET scanned_at=EXCLUDED.scanned_at'


def _linhas_de_preco(prices_data):
    """Linhas do chunk, uma por (item, cidade, qualidade) — a última vence.
    Repetida no mesmo INSERT o Postgres recusa o comando inteiro ("ON CONFLICT
    DO UPDATE command cannot affect row a second time")."""
    unicas = {}
    for r in prices_data or []:
        iid  = r.get('item_id', '')
        city = r.get('city', '')
        if not iid or not city:
            continue
        q = r.get('quality', 1)
        unicas[(iid, city, q)] = (iid, city, q,
                                  r.get('sell_price_min', 0),
                                  r.get('sell_price_max', 0),
                                  r.get('buy_price_max', 0),
                                  r.get('sell_price_min_date', ''))
    return list(unicas.values())


def _save_prices(prices_data, conn=None, contagem=None):
    """Salva os preços de um chunk num comando SÓ. Preserva o preço antigo quando o novo é 0.

    Era executemany, que no pg8000 é um execute por linha: 2.463 itens x 8
    cidades x 5 qualidades = ~98 mil idas ao banco por ciclo, ~840s a cada
    30 min e a CPU do bot dobrada (revisão de 29/10, B-10). Agora é um INSERT
    com todas as linhas do chunk (~800) — umas 124 idas por ciclo.

    `conn`: a conexão do ciclo (update_prices_once abre uma só). Sem ela, abre
    e fecha a sua — cada conexão nova é um handshake TLS.

    Só regrava a linha cujo preço mudou (o WHERE do ON CONFLICT). Antes as ~100
    mil linhas eram reescritas a cada 30 min só pra andar o updated_at, que é o
    que o /preco e o site usam pra saber se o preço ainda vale. Esse "ainda
    vale" passou pra prices_scan: uma linha por ITEM conferido, na mesma
    transação — ~2,5 mil por ciclo em vez de ~100 mil (revisão de 29/10, B-10b).
    Quem lê usa o mais novo dos dois (ver market._get_prices).

    `contagem`: dict opcional; soma em 'gravadas' quantas linhas mudaram."""
    rows = _linhas_de_preco(prices_data)
    if not rows:
        return 0
    itens = list(dict.fromkeys(r[0] for r in rows))
    propria = conn is None
    if propria:
        conn = _get_conn()
    try:
        c = conn.cursor()
        sql = _SQL_PRECOS_INICIO + ','.join([_SQL_PRECOS_LINHA] * len(rows)) + _SQL_PRECOS_FIM
        c.execute(sql, [v for r in rows for v in r])
        if contagem is not None:
            contagem['gravadas'] = contagem.get('gravadas', 0) + max(0, c.rowcount or 0)
        c.execute(_SQL_SCAN_INICIO + ','.join([_SQL_SCAN_LINHA] * len(itens)) + _SQL_SCAN_FIM, itens)
        conn.commit()
        return len(rows)
    except Exception as e:
        print(f'[price_updater] Erro ao salvar: {e}', file=sys.stderr)
        try:
            conn.rollback()
        except Exception:
            pass
        if not propria:
            raise   # o ciclo descarta a conexão e abre outra
        return 0
    finally:
        if propria:
            try: conn.close()
            except Exception: pass

# ── Configuração AODP Americas ─────────────────────────────────────────────────
AODP      = 'https://west.albion-online-data.com/api/v2/stats/prices/'
LOCATIONS = 'Caerleon,Martlock,Thetford,Lymhurst,Bridgewatch,FortSterling,Brecilien,BlackMarket'
QUALITIES = '1,2,3,4,5'
HEADERS   = {
    'Accept-Encoding': 'gzip, deflate',
    'Accept':          'application/json',
    'User-Agent':      'XnoMercy-Bot/2.0 (price-cache; west server)',
}
CHUNK_SIZE       = 20    # itens por request (limite AODP)
TENTATIVAS_429   = 3     # mesmo chunk, com espera crescente, antes de desistir dele
DELAY_BETWEEN    = 0.4   # segundos entre requests (~150 req/min, seguro)
INTERVAL_MINUTES = 30    # atualização a cada 30 minutos

# ── Lista de todos os itens a cachear ─────────────────────────────────────────
def _gen(bases, tiers, encs=None):
    encs = encs or [0]
    return [
        f'T{t}_{b}' + (f'@{e}' if e > 0 else '')
        for t in tiers for b in bases for e in encs
    ]

ALL_ITEMS = list(dict.fromkeys(
    # Armas T4-T8 (base + enc 1,2,3)
    _gen([
        'MAIN_SWORD','2H_SWORD','MAIN_AXE','2H_AXE','MAIN_MACE','2H_MACE',
        'MAIN_HAMMER','2H_HAMMER','MAIN_BOW','2H_BOW','MAIN_CROSSBOW','2H_CROSSBOW',
        'MAIN_SPEAR','2H_SPEAR','MAIN_DAGGER','2H_DAGGER',
        'MAIN_QUARTERSTAFF','2H_QUARTERSTAFF',
        'MAIN_FIRESTAFF','2H_FIRESTAFF','MAIN_FROSTSTAFF','2H_FROSTSTAFF',
        'MAIN_ARCANESTAFF','2H_ARCANESTAFF','MAIN_HOLYSTAFF','2H_HOLYSTAFF',
        'MAIN_NATURESTAFF','2H_NATURESTAFF','MAIN_CURSEDSTAFF','2H_CURSEDSTAFF',
        '2H_SHAPESHIFTER',
    ], [4,5,6,7,8], [0,1,2,3]) +
    # Off-hands T4-T8
    _gen(['OFF_SHIELD','OFF_BOOK','OFF_ORB','OFF_TORCH','OFF_HORN'], [4,5,6,7,8], [0,1,2,3]) +
    # Armaduras T4-T8
    _gen([
        'HEAD_LEATHER','HEAD_PLATE','HEAD_CLOTH',
        'ARMOR_LEATHER','ARMOR_PLATE','ARMOR_CLOTH','ARMOR_KEEPER','ARMOR_HELL','ARMOR_ROYAL',
        'SHOES_LEATHER','SHOES_PLATE','SHOES_CLOTH',
    ], [4,5,6,7,8], [0,1,2,3]) +
    # Recursos brutos T2-T8
    _gen(['ORE','HIDE','FIBER','WOOD','ROCK'], [2,3,4,5,6,7,8], [0,1,2,3]) +
    # Refinados T2-T8
    _gen(['METALBAR','LEATHER','CLOTH','PLANKS','STONEBLOCK'], [2,3,4,5,6,7,8], [0,1,2,3]) +
    # Artefatos e materiais
    _gen(['SOUL','RUNE','RELIC','ESSENCE'], [4,5,6,7,8]) +
    _gen([
        'ARTEFACT_SWORD','ARTEFACT_AXE','ARTEFACT_MACE','ARTEFACT_HAMMER',
        'ARTEFACT_BOW','ARTEFACT_CROSSBOW','ARTEFACT_SPEAR','ARTEFACT_DAGGER',
        'ARTEFACT_QUARTERSTAFF','ARTEFACT_FIRESTAFF','ARTEFACT_FROSTSTAFF',
        'ARTEFACT_ARCANESTAFF','ARTEFACT_HOLYSTAFF','ARTEFACT_NATURESTAFF',
        'ARTEFACT_CURSEDSTAFF',
    ], [4,5,6,7,8]) +
    # Montarias
    [f'T{t}_HORSE'        for t in [3,4,5,6,7,8]] +
    [f'T{t}_TRANSPORT_OX' for t in [3,4,5,6,7,8]] +
    ['T5_COUGAR_BEAST','T4_GIANTSTAG','T6_GIANTSTAG',
     'T6_DIREWOLF_BEAST','T8_DIREWOLF_BEAST',
     'T7_DIREBOAR_BEAST','T8_DIREBEAR_BEAST',
     'T7_SWAMPDRAGON_BEAST','T8_SWAMPDRAGON_BEAST','T8_MAMMOTH_BEAST'] +
    # Bolsas
    _gen(['BAG'], [4,5,6,7,8]) +
    # Comida T3-T8
    _gen([
        'MEAL_SOUP','MEAL_PIE','MEAL_SALAD','MEAL_ROAST',
        'MEAL_STEW','MEAL_OMELETTE','MEAL_SOUP_FISH','MEAL_ROAST_FISH',
    ], [3,4,5,6,7,8]) +
    # Poções T3-T8
    _gen([
        'POTION_HEAL','POTION_ENERGY','POTION_COOLDOWN',
        'POTION_STONESKIN','POTION_REVIVE','POTION_SLOWFIELD',
        'POTION_POISON','POTION_STRENGHTPOTION','POTION_INVISIBILITY',
    ], [3,4,5,6,7,8]) +
    # Variantes únicas de armas (Undead, Keeper, Hellion, Royal)
    _gen([
        'MAIN_SWORD_UNDEAD','MAIN_SWORD_KEEPER','MAIN_SWORD_HELL','MAIN_SWORD_ROYALE',
        '2H_SWORD_UNDEAD','2H_SWORD_KEEPER','2H_SWORD_HELL','2H_SWORD_ROYALE',
        'MAIN_AXE_UNDEAD','MAIN_AXE_KEEPER','MAIN_AXE_HELL',
        '2H_AXE_UNDEAD','2H_AXE_KEEPER','2H_AXE_HELL','2H_AXE_ROYALE',
        'MAIN_MACE_UNDEAD','MAIN_MACE_KEEPER','MAIN_MACE_HELL','MAIN_MACE_ROYALE',
        '2H_MACE_UNDEAD','2H_MACE_KEEPER','2H_MACE_HELL',
        'MAIN_BOW_UNDEAD','MAIN_BOW_KEEPER','MAIN_BOW_HELL',
        '2H_BOW_UNDEAD','2H_BOW_KEEPER','2H_BOW_HELL','2H_BOW_ROYALE',
        'MAIN_CROSSBOW_UNDEAD','MAIN_CROSSBOW_KEEPER',
        '2H_CROSSBOW_UNDEAD','2H_CROSSBOW_KEEPER','2H_CROSSBOW_HELL',
        'MAIN_SPEAR_UNDEAD','MAIN_SPEAR_KEEPER','MAIN_SPEAR_HELL',
        '2H_SPEAR_UNDEAD','2H_SPEAR_KEEPER','2H_SPEAR_HELL','2H_SPEAR_ROYALE',
        'MAIN_DAGGER_UNDEAD','MAIN_DAGGER_KEEPER','MAIN_DAGGER_HELL',
        '2H_DAGGER_UNDEAD','2H_DAGGER_KEEPER','2H_DAGGER_HELL','2H_DAGGER_ROYALE',
        'MAIN_QUARTERSTAFF_UNDEAD','MAIN_QUARTERSTAFF_KEEPER','MAIN_QUARTERSTAFF_HELL',
        '2H_QUARTERSTAFF_UNDEAD','2H_QUARTERSTAFF_KEEPER','2H_QUARTERSTAFF_ROYALE',
        'MAIN_FIRESTAFF_UNDEAD','MAIN_FIRESTAFF_KEEPER','MAIN_FIRESTAFF_HELL',
        '2H_FIRESTAFF_UNDEAD','2H_FIRESTAFF_KEEPER','2H_FIRESTAFF_HELL','2H_FIRESTAFF_ROYALE',
        'MAIN_FROSTSTAFF_UNDEAD','MAIN_FROSTSTAFF_KEEPER','MAIN_FROSTSTAFF_HELL',
        '2H_FROSTSTAFF_UNDEAD','2H_FROSTSTAFF_KEEPER','2H_FROSTSTAFF_ROYALE',
        'MAIN_ARCANESTAFF_UNDEAD','MAIN_ARCANESTAFF_KEEPER','MAIN_ARCANESTAFF_HELL',
        '2H_ARCANESTAFF_UNDEAD','2H_ARCANESTAFF_KEEPER','2H_ARCANESTAFF_ROYALE',
        'MAIN_HOLYSTAFF_UNDEAD','MAIN_HOLYSTAFF_KEEPER','MAIN_HOLYSTAFF_HELL',
        '2H_HOLYSTAFF_UNDEAD','2H_HOLYSTAFF_KEEPER','2H_HOLYSTAFF_ROYALE',
        'MAIN_NATURESTAFF_UNDEAD','MAIN_NATURESTAFF_KEEPER','MAIN_NATURESTAFF_HELL',
        '2H_NATURESTAFF_UNDEAD','2H_NATURESTAFF_KEEPER','2H_NATURESTAFF_ROYALE',
        'MAIN_CURSEDSTAFF_UNDEAD','MAIN_CURSEDSTAFF_KEEPER','MAIN_CURSEDSTAFF_HELL',
        '2H_CURSEDSTAFF_UNDEAD','2H_CURSEDSTAFF_KEEPER','2H_CURSEDSTAFF_ROYALE',
    ], [4,5,6,7,8]) +
    # Armaduras variantes únicas
    _gen([
        'HEAD_CLOTH_UNDEAD','HEAD_CLOTH_HELL','HEAD_CLOTH_ROYALE','HEAD_CLOTH_AVALON',
        'HEAD_LEATHER_UNDEAD','HEAD_LEATHER_KEEPER','HEAD_LEATHER_HELL','HEAD_LEATHER_ROYALE',
        'HEAD_PLATE_UNDEAD','HEAD_PLATE_KEEPER','HEAD_PLATE_HELL','HEAD_PLATE_ROYALE',
        'ARMOR_CLOTH_UNDEAD','ARMOR_CLOTH_HELL','ARMOR_CLOTH_ROYALE',
        'ARMOR_LEATHER_UNDEAD','ARMOR_LEATHER_KEEPER','ARMOR_LEATHER_HELL','ARMOR_LEATHER_ROYALE',
        'ARMOR_PLATE_UNDEAD','ARMOR_PLATE_KEEPER','ARMOR_PLATE_HELL','ARMOR_PLATE_ROYALE',
        'SHOES_CLOTH_UNDEAD','SHOES_CLOTH_HELL','SHOES_CLOTH_ROYALE',
        'SHOES_LEATHER_UNDEAD','SHOES_LEATHER_KEEPER','SHOES_LEATHER_HELL','SHOES_LEATHER_ROYALE',
        'SHOES_PLATE_UNDEAD','SHOES_PLATE_KEEPER','SHOES_PLATE_HELL','SHOES_PLATE_ROYALE',
    ], [4,5,6,7,8]) +
    # Equipamento de coleta T4-T8
    _gen([
        'HEAD_GATHERER_MINER','HEAD_GATHERER_LUMBERJACK','HEAD_GATHERER_HARVESTER',
        'HEAD_GATHERER_QUARRYMAN','HEAD_GATHERER_FISHER',
        'ARMOR_GATHERER_MINER','ARMOR_GATHERER_LUMBERJACK','ARMOR_GATHERER_HARVESTER',
        'ARMOR_GATHERER_QUARRYMAN','ARMOR_GATHERER_FISHER',
        'SHOES_GATHERER_MINER','SHOES_GATHERER_LUMBERJACK','SHOES_GATHERER_HARVESTER',
        'SHOES_GATHERER_QUARRYMAN','SHOES_GATHERER_FISHER',
    ], [4,5,6,7,8]) +
    # Jornais T1-T8
    _gen([
        'JOURNAL_WARRIOR_EMPTY','JOURNAL_WARRIOR_FULL',
        'JOURNAL_MAGE_EMPTY','JOURNAL_MAGE_FULL',
        'JOURNAL_HUNTER_EMPTY','JOURNAL_HUNTER_FULL',
        'JOURNAL_GATHERING_AXE_EMPTY','JOURNAL_GATHERING_AXE_FULL',
        'JOURNAL_GATHERING_PICKAXE_EMPTY','JOURNAL_GATHERING_PICKAXE_FULL',
        'JOURNAL_GATHERING_SICKLE_EMPTY','JOURNAL_GATHERING_SICKLE_FULL',
        'JOURNAL_GATHERING_QUARRY_EMPTY','JOURNAL_GATHERING_QUARRY_FULL',
        'JOURNAL_GATHERING_FISHING_EMPTY','JOURNAL_GATHERING_FISHING_FULL',
    ], [1,2,3,4,5,6,7,8]) +
    # Peixes T1-T5
    _gen([
        'FISH_FRESHWATER_BASS','FISH_FRESHWATER_BLEAK','FISH_FRESHWATER_BREAM',
        'FISH_FRESHWATER_CARP','FISH_FRESHWATER_CATFISH','FISH_FRESHWATER_PIKE',
        'FISH_SALTWATER_COD','FISH_SALTWATER_HERRING','FISH_SALTWATER_TUNA',
        'FISH_SALTWATER_SHARK',
    ], [1,2,3,4,5]) +
    # Comida extra + peixes processados
    _gen([
        'MEAL_SOUP_FISH','MEAL_ROAST_FISH','MEAL_SALAD_FISH','MEAL_PIE_FISH',
        'MEAL_SANDWICH',
    ], [3,4,5,6,7,8]) +
    # ── Fazenda/Ilha (calculadora de Ilha do site lê o prices_cache via L2) ──
    # Sementes de cultura + culturas colhidas (T1-T8)
    ['T1_FARM_CARROT_SEED','T2_FARM_BEAN_SEED','T3_FARM_WHEAT_SEED','T4_FARM_TURNIP_SEED',
     'T5_FARM_CABBAGE_SEED','T6_FARM_POTATO_SEED','T7_FARM_CORN_SEED','T8_FARM_PUMPKIN_SEED',
     'T1_CARROT','T2_BEAN','T3_WHEAT','T4_TURNIP','T5_CABBAGE','T6_POTATO','T7_CORN','T8_PUMPKIN'] +
    # Sementes de erva + ervas colhidas (T2-T8)
    ['T2_FARM_AGARIC_SEED','T3_FARM_COMFREY_SEED','T4_FARM_BURDOCK_SEED','T5_FARM_TEASEL_SEED',
     'T6_FARM_FOXGLOVE_SEED','T7_FARM_MULLEIN_SEED','T8_FARM_YARROW_SEED',
     'T2_AGARIC','T3_COMFREY','T4_BURDOCK','T5_TEASEL','T6_FOXGLOVE','T7_MULLEIN','T8_YARROW'] +
    # Animais de consumo (filhote + adulto) e produtos contínuos
    ['T3_FARM_CHICKEN_BABY','T4_FARM_GOAT_BABY','T5_FARM_GOOSE_BABY',
     'T6_FARM_SHEEP_BABY','T7_FARM_PIG_BABY','T8_FARM_COW_BABY',
     'T3_FARM_CHICKEN_GROWN','T4_FARM_GOAT_GROWN','T5_FARM_GOOSE_GROWN',
     'T6_FARM_SHEEP_GROWN','T7_FARM_PIG_GROWN','T8_FARM_COW_GROWN',
     'T3_EGG','T5_EGG','T4_MILK','T6_MILK','T8_MILK'] +
    # Montarias de fazenda (filhote + adulto) — mesmos ranges do pg_ilha.html
    _gen(['FARM_OX_BABY','FARM_OX_GROWN','FARM_HORSE_BABY','FARM_HORSE_GROWN',
          'FARM_BOAR_BABY','FARM_BOAR_GROWN'], [3,4,5,6,7,8]) +
    _gen(['FARM_ARMOREDHORSE_BABY','FARM_ARMOREDHORSE_GROWN',
          'FARM_DIREWOLF_BABY','FARM_DIREWOLF_GROWN'], [4,5,6,7,8])
))

# Session HTTP com keep-alive (reutiliza conexão TCP com AODP)
_session = requests.Session()
_session.headers.update(HEADERS)
_session.mount('https://', requests.adapters.HTTPAdapter(
    pool_connections=2, pool_maxsize=4
))

# ── Alertas de preço ────────────────────────────────────────────────────────────
CITY_LABELS = {
    'Caerleon': 'Caerleon', 'Martlock': 'Martlock', 'Thetford': 'Thetford',
    'Lymhurst': 'Lymhurst', 'Bridgewatch': 'Bridgewatch',
    'FortSterling': 'Fort Sterling', 'Brecilien': 'Brecilien', 'BlackMarket': 'Black Market',
}


def _get_active_alerts():
    try:
        with _db() as conn:
            c = conn.cursor()
            c.execute('SELECT id, discord_id, item_id, quality, city, direction, target_price FROM price_alerts WHERE active = TRUE')
            return c.fetchall()
    except Exception as e:
        print(f'[price_updater] buscar alertas: {e}', file=sys.stderr)
        return []


def _get_matching_prices(item_id, quality, city):
    try:
        with _db() as conn:
            c = conn.cursor()
            if city:
                c.execute('SELECT city, sell_min FROM prices_cache WHERE item_id=%s AND quality=%s AND city=%s AND sell_min > 0', (item_id, quality, city))
            else:
                c.execute('SELECT city, sell_min FROM prices_cache WHERE item_id=%s AND quality=%s AND sell_min > 0', (item_id, quality))
            return c.fetchall()
    except Exception as e:
        print(f'[price_updater] checar preço do alerta: {e}', file=sys.stderr)
        return []


def _get_item_name(item_id):
    try:
        with _db() as conn:
            c = conn.cursor()
            c.execute('SELECT name_pt FROM items_catalog WHERE unique_name=%s', (item_id,))
            row = c.fetchone()
            return row[0] if row and row[0] else item_id
    except Exception as e:
        print(f'[nome_pt] {e!r}', file=sys.stderr)
        return item_id


def _mark_alert_triggered(alert_id):
    try:
        with _db() as conn:
            c = conn.cursor()
            c.execute("UPDATE price_alerts SET active=FALSE, triggered_at=NOW() WHERE id=%s", (alert_id,))
            conn.commit()
    except Exception as e:
        print(f'[price_updater] marcar alerta disparado: {e}', file=sys.stderr)


async def _check_price_alerts(bot):
    """Roda ao final de cada ciclo de 30min — compara os alertas ativos contra o
    prices_cache que acabou de ser atualizado e avisa por DM quem cadastrou."""
    if bot is None:
        return
    loop = asyncio.get_event_loop()
    # No executor: era chamada direto, e a consulta (com conexão TLS nova)
    # rodava dentro do event loop, travando o bot (B-15).
    alerts = await loop.run_in_executor(None, _get_active_alerts)
    if not alerts:
        return
    fired = 0
    for alert_id, discord_id, item_id, quality, city, direction, target_price in alerts:
        rows = await loop.run_in_executor(None, lambda i=item_id, q=quality, c=city: _get_matching_prices(i, q, c))
        hit = None
        for row_city, sell_min in rows:
            if direction == 'below' and sell_min <= target_price:
                hit = (row_city, sell_min)
                break
            if direction == 'above' and sell_min >= target_price:
                hit = (row_city, sell_min)
                break
        if not hit:
            continue

        row_city, sell_min = hit
        name = await loop.run_in_executor(None, lambda i=item_id: _get_item_name(i))
        city_label = CITY_LABELS.get(row_city, row_city)
        cmp_word = 'caiu pra' if direction == 'below' else 'subiu pra'
        try:
            user = bot.get_user(int(discord_id)) or await bot.fetch_user(int(discord_id))
            if user:
                await user.send(
                    f'🔔 **Alerta de preço disparado!**\n'
                    f'**{name}** {cmp_word} **{sell_min:,}**' +
                    f' em **{city_label}** (alvo: {target_price:,})' +
                    f'\nEsse alerta foi desativado — cadastre de novo com `/alerta_preco` se quiser continuar acompanhando.'
                )
        except Exception as e:
            print(f'[price_updater] DM de alerta falhou pra {discord_id}: {e}', file=sys.stderr)
        await loop.run_in_executor(None, lambda a=alert_id: _mark_alert_triggered(a))
        fired += 1
    if fired:
        print(f'[price_updater] {fired} alerta(s) de preço disparado(s)')


# ── Fila de demanda ────────────────────────────────────────────────────────────
def _get_demand_items(limit=200):
    """Itens consultados pelo site nos últimos 7 dias que NÃO estão no catálogo
    fixo — entram no scan da rodada (teto de 200 pra rodada não crescer sem
    controle; os mais consultados vêm primeiro)."""
    try:
        conn = _get_conn()
        c = conn.cursor()
        c.execute('''SELECT item_id FROM price_demand
                     WHERE requested_at > NOW() - INTERVAL '7 days'
                     ORDER BY hits DESC, requested_at DESC LIMIT %s''', (limit,))
        rows = c.fetchall()
        conn.close()
        known = set(ALL_ITEMS)
        return [r[0] for r in rows if r[0] not in known]
    except Exception as e:
        print(f'[price_updater] fila de demanda: {e}', file=sys.stderr)
        return []

# ── Funções principais ─────────────────────────────────────────────────────────
async def update_prices_once(bot=None):
    """Faz uma rodada completa: busca todos os itens e salva no banco."""
    import time
    start      = time.time()
    total_rows = 0
    errors     = 0
    contagem   = {'gravadas': 0}   # linhas que mudaram de verdade (ver _save_prices)
    loop       = asyncio.get_event_loop()

    demand     = await loop.run_in_executor(None, _get_demand_items)
    scan_items = ALL_ITEMS + demand
    total_ch   = (len(scan_items) + CHUNK_SIZE - 1) // CHUNK_SIZE

    print(f'[price_updater] Iniciando: {len(scan_items)} itens '
          f'({len(demand)} da fila de demanda), {total_ch} chunks')

    conn = None   # uma conexão pro ciclo inteiro (ver _save_prices)
    try:
        for i in range(0, len(scan_items), CHUNK_SIZE):
            chunk = ','.join(scan_items[i:i+CHUNK_SIZE])
            url   = f'{AODP}{chunk}.json?locations={LOCATIONS}&qualities={QUALITIES}'
            # 429: espera e repete O MESMO chunk. Antes o `continue` avançava
            # pro próximo e os 20 itens ficavam fora do ciclo (B-14).
            for tentativa in range(1, TENTATIVAS_429 + 1):
                try:
                    # run_in_executor: não bloqueia o event loop do bot durante o request HTTP
                    resp = await loop.run_in_executor(
                        None,
                        lambda u=url: _session.get(u, timeout=15)
                    )
                    if resp.status_code == 429 and tentativa < TENTATIVAS_429:
                        print(f'[price_updater] Rate limit no chunk {i//CHUNK_SIZE+1}/{total_ch}, '
                              f'aguardando {15 * tentativa}s (tentativa {tentativa})...')
                        await asyncio.sleep(15 * tentativa)
                        continue
                    if resp.ok:
                        data = resp.json()
                        if conn is None:
                            conn = await loop.run_in_executor(None, _get_conn)
                        try:
                            saved = await loop.run_in_executor(
                                None, lambda d=data, k=conn: _save_prices(d, k, contagem))
                        except Exception:
                            # conexão suspeita: descarta, o próximo chunk abre outra
                            errors += 1
                            with contextlib.suppress(Exception):
                                conn.close()
                            conn = None
                            saved = 0
                        total_rows += saved
                    else:
                        errors += 1
                        print(f'[price_updater] HTTP {resp.status_code} no chunk {i//CHUNK_SIZE+1}')
                except Exception as e:
                    errors += 1
                    print(f'[price_updater] Erro no chunk {i//CHUNK_SIZE+1}: {e}', file=sys.stderr)
                break

            # Controla velocidade: ~150 req/min (limite oficial: 180/min)
            await asyncio.sleep(DELAY_BETWEEN)
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()

    elapsed = time.time() - start
    print(f'[price_updater] Concluído: {total_rows} registros ({contagem["gravadas"]} mudaram), '
          f'{errors} erros, {elapsed:.0f}s')

    # Checa alertas de preço com os dados que acabaram de ser salvos — precisa
    # do `bot` pra mandar DM, por isso só roda quando chamado a partir do loop
    # principal (start_price_updater), nunca de um teste isolado.
    try:
        await _check_price_alerts(bot)
    except Exception as e:
        print(f'[price_updater] Erro ao checar alertas: {e}', file=sys.stderr)

    return total_rows

async def start_price_updater(bot=None):
    """
    Loop principal. Roda para sempre enquanto o bot estiver ligado.
    Chame com: asyncio.create_task(start_price_updater(bot))
    `bot` é opcional só pra não quebrar quem já chamava sem argumento — sem ele,
    os alertas de preço não conseguem mandar DM (ficam ativos, só não disparam).
    """
    # Cria a tabela se não existir
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, _init_table)

    print(f'[price_updater] Iniciado — atualiza a cada {INTERVAL_MINUTES} minutos')
    print(f'[price_updater] Total de itens no cache: {len(ALL_ITEMS)}')

    # Espera antes do primeiro ciclo. Ele leva ~180s gravando 100 mil registros,
    # e começando junto com o boot caía exatamente na janela em que a guild volta
    # a usar o bot — a hora de menos folga pra disputar o banco. O cache de preço
    # tolera bem esses 2 minutos a mais; ele já existe do ciclo anterior.
    await asyncio.sleep(120)

    try:
        await update_prices_once(bot)
    except Exception as e:
        print(f'[price_updater] Erro na primeira execução: {e}', file=sys.stderr)

    # Loop de 30 em 30 minutos
    while True:
        try:
            await asyncio.sleep(INTERVAL_MINUTES * 60)
            await update_prices_once(bot)
        except asyncio.CancelledError:
            print('[price_updater] Encerrado.')
            break
        except Exception as e:
            print(f'[price_updater] Erro no loop: {e}', file=sys.stderr)
            await asyncio.sleep(60)  # Espera 1 min e tenta de novo
