"""
database.py — PostgreSQL com pg8000 + connection pool + try/finally
OTIMIZADO: todas as funcoes protegidas contra vazamento de conexao
"""

import asyncio
import functools
import sys
import os, socket, threading, time
from concurrent.futures import ThreadPoolExecutor
import pg8000.dbapi
import pg8000.exceptions
from urllib.parse import urlparse
from datetime import datetime


async def run_db(fn, *args, **kwargs):
    """Roda uma função de banco (síncrona) numa thread, liberando o event loop.

    Todas as funções deste módulo usam pg8000, que é SÍNCRONO — chamadas direto de
    dentro de um handler async do discord.py bloqueiam o bot inteiro enquanto
    esperam a resposta do Postgres (que está na rede, não local). Numa CTA com 20
    pessoas digitando o número do slot ao mesmo tempo, isso vira uma fila: cada
    mensagem faz várias consultas e ninguém mais é atendido no meio.

    Usar nos caminhos de alto tráfego:  await database.run_db(database.assign_slot, ...)

    Roda num executor PRÓPRIO e limitado a _MAX_POOL threads, não no executor
    padrão do asyncio (que vai a 32). Com o executor padrão, uma rajada — 20
    pessoas digitando o número do slot no mesmo segundo — dispara mais consultas
    simultâneas do que o pool tem conexões, e cada thread sobrando abre uma
    conexão nova direto no Postgres. Passando do limite do servidor, a conexão é
    recusada e a consulta falha. Limitando o executor ao tamanho do pool, a
    rajada vira fila e as conexões são reaproveitadas.
    """
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs) if kwargs else functools.partial(fn, *args)
    return await loop.run_in_executor(_db_executor, call)

DATABASE_URL = os.getenv('DATABASE_URL')

# Marcador de reserva de ticket: a linha existe no banco antes do canal existir
# no Discord (ver reservar_ticket). Quem le channel_id precisa ignorar esses.
RESERVA_PREFIXO = 'reservando:'

def violacao_de_unicidade(e) -> bool:
    """True quando o Postgres recusou por índice único (SQLSTATE 23505).

    Não dá pra usar `except pg8000.dbapi.IntegrityError`: o pg8000 levanta
    `DatabaseError` pra erro vindo do servidor, então o except tipado nunca
    casava. O efeito prático foi ruim — dois jogadores disputando o mesmo slot é
    operação NORMAL, e a colisão caía no ramo de falha, fazendo o segundo ler
    "falha no banco" em vez de "slot já ocupado".

    O SQLSTATE vem no dicionário da exceção, na chave 'C'. O texto é conferido
    só como rede de segurança, caso o formato mude entre versões.
    """
    args = getattr(e, 'args', None)
    if args and isinstance(args[0], dict) and args[0].get('C') == '23505':
        return True
    t = str(e).lower()
    return '23505' in t or 'duplicate key' in t


# ── Connection Pool ───────────────────────────────────────────────────────────
_pool = []
_pool_lock = threading.Lock()
_MAX_POOL = 5
_db_executor = ThreadPoolExecutor(max_workers=_MAX_POOL, thread_name_prefix='db')

# O SELECT 1 antes de cada uso dobrava as idas ao banco. Só testa a que ficou parada
# mais que isso; uma usada agora há pouco está viva. É a regra do site (db.py), e só
# vale junto com a _Conexao abaixo (PERF-08, revisão de 12/2026).
_PING_SE_PARADA = 30   # segundos


class _Conexao(pg8000.dbapi.Connection):
    """Conexão que lembra se um comando parou no meio. Igual à do site (db.py).

    O pg8000 não fecha a conexão num erro de rede. Sem esta marca, o release() a
    guardava de novo com horário novo, e a mesma conexão morta voltava a cada uso.

    Não é só a rede: num texto que não dá pra mandar, ou num valor que o Python não
    entende, ele para com uma resposta por ler. Quem seguisse na mesma conexão lia a
    resposta do comando anterior. Por isso, depois disso, ela recusa tudo."""
    _morta = False

    def _vigiar(self, f, a, k):
        if self._morta:
            raise pg8000.exceptions.InterfaceError('um comando parou no meio; esta conexão não serve mais')
        try:
            return f(*a, **k)
        except Exception as e:
            # Erro do servidor traz o dicionário com o SQLSTATE, e a conexão segue boa.
            # Sem ele, foi a rede ou a leitura parou no meio: não dá pra usar de novo.
            if not (e.args and isinstance(e.args[0], dict)):
                self._morta = True
            raise

    def rollback(self):
        # Morta: o que não teve commit se desfaz ao fechar. Sem isto, o rollback do
        # `except` virava um segundo erro e escondia o primeiro. Quem segue em frente
        # depois dele precisa olhar a _morta (init_db, rastrear_discord_id, relatório).
        if not self._morta:
            super().rollback()

    def execute_simple(self, *a, **k):
        return self._vigiar(super().execute_simple, a, k)

    def execute_unnamed(self, *a, **k):
        return self._vigiar(super().execute_unnamed, a, k)

    def execute_named(self, *a, **k):
        return self._vigiar(super().execute_named, a, k)


def get_connection():
    # Nada que espere a rede roda com a trava fechada, aqui e no release(): senão
    # todas as threads de banco ficam esperando a resposta de uma só.
    while True:
        with _pool_lock:
            if not _pool:
                break
            conn, devolvida_em = _pool.pop()
        if time.time() - devolvida_em < _PING_SE_PARADA:
            return conn
        try:
            conn.cursor().execute('SELECT 1')
            return conn
        except Exception:
            fechar(conn)   # morreu parada: fecha esta e tenta a próxima

    url = urlparse(DATABASE_URL)
    conn = pg8000.dbapi.connect(
        host=url.hostname, port=url.port or 5432,
        database=url.path[1:], user=url.username,
        password=url.password, ssl_context=True, timeout=15
    )
    if type(conn) is pg8000.dbapi.Connection:
        conn.__class__ = _Conexao
    return sem_nagle(conn)


def sem_nagle(conn):
    """Liga TCP_NODELAY — o pg8000 nao liga, o libpq (driver oficial) liga
    sempre. No site, pelo proxy publico, a falta dele custava ~800ms por ida ao
    banco (home de 810ms caiu pra 12ms em 28/09). Aqui a rede e' privada e o
    efeito deve ser menor; fica pelo mesmo motivo do libpq."""
    try:
        conn._usock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception as e:
        print(f'[DB] TCP_NODELAY: {e!r}', file=sys.stderr)
    return conn

def release(conn):
    if conn is None: return
    if len(_pool) < _MAX_POOL and not getattr(conn, '_morta', False):
        try:
            # O rollback() do pg8000 são 3 idas ao banco; assim é 1.
            if conn._in_transaction:
                conn.execute_simple('ROLLBACK')
            with _pool_lock:
                if len(_pool) < _MAX_POOL:
                    _pool.append((conn, time.time()))
                    return
        except Exception:
            pass   # não voltou limpa: em vez de guardar, fecha
    fechar(conn)


def fechar(conn):
    """Fecha sem levantar: a conexão já ia embora, e a sessão no servidor acaba junto."""
    try:
        conn.close()
    except Exception:
        pass   # já estava caída


def desfazer(conn):
    """ROLLBACK de dentro de um `except`: não levanta, para o erro que está em curso continuar sendo o que aparece."""
    try:
        conn.rollback()
    except Exception:
        pass   # conexão caída: o que não teve commit, o servidor desfaz sozinho


def _row_to_dict(row, keys):
    return dict(zip(keys, row)) if row else None


# ── Init ───────────────────────────────────────────────────────────────────────
def _colunas_existentes(c) -> set:
    """{(tabela, coluna)} do schema public, numa consulta só.

    Existe pra evitar `ALTER TABLE`. O `IF NOT EXISTS` engana: o Postgres pega o
    lock ACCESS EXCLUSIVE na tabela ANTES de checar se a coluna já está lá — um
    ALTER que não faz nada ainda tranca a tabela inteira.

    Aqui pesava mais que no site: o `init_db` roda no `on_ready`, e o discord.py
    chama `on_ready` DE NOVO a cada reconexão (desde 12/2026 ele só repete se tiver
    falhado). Uma noite com a rede oscilando trancava as tabelas várias vezes, no
    mesmo banco em que o site estava fazendo o mesmo. É de onde vinham os
    deadlocks que apareceram 3 vezes nos testes de 07/08.

    Ler o information_schema é barato e não pega lock nenhum."""
    c.execute("""SELECT table_name, column_name FROM information_schema.columns
                 WHERE table_schema = 'public'""")
    return {(t, col) for t, col in c.fetchall()}


def init_db():
    conn = get_connection()
    try:
        c = conn.cursor()
        _ja_tem = _colunas_existentes(c)

        def garantir_coluna(tabela, coluna, definicao):
            """Só toca na tabela se a coluna faltar de verdade."""
            if (tabela, coluna) in _ja_tem:
                return
            c.execute(f'ALTER TABLE {tabela} ADD COLUMN IF NOT EXISTS {coluna} {definicao}')

        c.execute('''CREATE TABLE IF NOT EXISTS guild_config (
            key   TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')''')
        c.execute('''CREATE TABLE IF NOT EXISTS permissions (
            permission TEXT NOT NULL, role_name TEXT NOT NULL,
            PRIMARY KEY (permission, role_name))''')
        c.execute('''CREATE TABLE IF NOT EXISTS players (
            discord_id TEXT PRIMARY KEY, username TEXT NOT NULL,
            balance FLOAT DEFAULT 0.0, total_earned FLOAT DEFAULT 0.0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
        c.execute('''CREATE TABLE IF NOT EXISTS events (
            id SERIAL PRIMARY KEY, guild_id TEXT NOT NULL,
            channel_id TEXT DEFAULT '', voice_channel_id TEXT DEFAULT '',
            creator_id TEXT NOT NULL, creator_name TEXT NOT NULL,
            title TEXT NOT NULL, status TEXT DEFAULT 'active',
            total_value FLOAT DEFAULT 0.0, repair_value FLOAT DEFAULT 0.0,
            net_value FLOAT DEFAULT 0.0, approved_by TEXT DEFAULT '',
            approved_at TEXT DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            finished_at TEXT DEFAULT '')''')
        # Quantas vezes o depósito foi recusado. O envio atual é recusas + 1.
        garantir_coluna('events', 'recusas', 'INTEGER NOT NULL DEFAULT 0')
        c.execute('''CREATE TABLE IF NOT EXISTS event_participants (
            id SERIAL PRIMARY KEY, event_id INTEGER NOT NULL,
            discord_id TEXT NOT NULL, username TEXT NOT NULL,
            share FLOAT DEFAULT 100.0, UNIQUE(event_id, discord_id))''')
        c.execute('''CREATE TABLE IF NOT EXISTS transactions (
            id SERIAL PRIMARY KEY, discord_id TEXT NOT NULL,
            amount FLOAT NOT NULL, type TEXT NOT NULL,
            description TEXT DEFAULT '', created_by TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
        # Tabela do SITE (event_id aqui referencia scheduled_events, não `events`
        # acima) — o bot só lê/escreve pra postar a aprovação com botão no
        # financeiro quando o split é criado pelo site (/eventos/finalizar).
        # CREATE TABLE aqui é defensivo (idempotente) caso o bot suba antes do
        # site numa base nova; o schema real é o mesmo que o site já mantém.
        c.execute('''CREATE TABLE IF NOT EXISTS pending_splits (
            id SERIAL PRIMARY KEY, event_id INTEGER NOT NULL,
            total_loot BIGINT DEFAULT 0, repair_cost BIGINT DEFAULT 0,
            guild_tax_pct REAL DEFAULT 5, vendor_tax_pct REAL DEFAULT 15,
            per_player BIGINT DEFAULT 0, num_players INTEGER DEFAULT 0,
            participants_json TEXT DEFAULT '[]', submitted_by TEXT DEFAULT '',
            submitted_at TIMESTAMP DEFAULT NOW(), status TEXT DEFAULT 'pending',
            reviewed_by TEXT DEFAULT '', reviewed_at TIMESTAMP,
            discord_message_id TEXT DEFAULT '')''')
        garantir_coluna('pending_splits', 'discord_message_id', "TEXT DEFAULT ''")
        # O motivo da recusa e para quem mandar a DM (V3-28). O site cria as mesmas três.
        garantir_coluna('pending_splits', 'motivo_recusa', "TEXT DEFAULT ''")
        garantir_coluna('pending_splits', 'enviado_por_id', "TEXT DEFAULT ''")
        garantir_coluna('pending_splits', 'avisar_recusa', 'BOOLEAN DEFAULT FALSE')
        c.execute('''CREATE TABLE IF NOT EXISTS tickets (
            id SERIAL PRIMARY KEY, channel_id TEXT UNIQUE,
            discord_id TEXT NOT NULL, username TEXT NOT NULL,
            ticket_type TEXT NOT NULL, status TEXT DEFAULT 'open',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
        # Um ticket aberto por pessoa+tipo. É o que faz a reserva em
        # reservar_ticket ser atômica: o 2º clique perde no banco em vez de
        # criar um canal órfão.
        #
        # Num commit separado e com except próprio: se já existirem duplicados de
        # antes desta correção, o CREATE falha, e ele NÃO pode derrubar o resto do
        # init_db nem impedir o bot de subir. Sem o índice, tickets seguem
        # funcionando — só sem a proteção contra duplo clique.
        #
        # Regear fica fora (18/11/2026): quem tem um pedido enviado/aprovado
        # esperando pagamento precisa abrir outro ticket pra uma morte nova. A
        # regra do regear mora em reservar_ticket; o duplo clique continua
        # barrado pelo channel_id UNIQUE do marcador de reserva.
        try:
            c.execute('''CREATE UNIQUE INDEX IF NOT EXISTS tickets_um_aberto_v2
                         ON tickets (discord_id, ticket_type)
                         WHERE status='open' AND ticket_type <> 'regear' ''')
            c.execute('DROP INDEX IF EXISTS tickets_um_aberto')
            conn.commit()
        except Exception as e:
            conn.rollback()
            if getattr(conn, '_morta', False):
                raise      # a conexão caiu: não é ticket duplicado, e o resto não roda
            print('[DB] indice tickets_um_aberto_v2 NAO criado: ' + repr(e), file=sys.stderr)
            print('[DB] provavelmente ha tickets abertos duplicados. Consulta pra achar:', file=sys.stderr)
            print("[DB]   SELECT discord_id, ticket_type, COUNT(*) FROM tickets "
                  "WHERE status='open' GROUP BY 1,2 HAVING COUNT(*) > 1;", file=sys.stderr)
        c.execute('''CREATE TABLE IF NOT EXISTS ticket_messages (
            ticket_type TEXT PRIMARY KEY, title TEXT NOT NULL, message TEXT NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS welcome_config (
            id INTEGER PRIMARY KEY, title TEXT NOT NULL DEFAULT 'Bem-vindo!',
            message TEXT NOT NULL DEFAULT 'Ola {nome}!', channel_id TEXT DEFAULT '')''')
        c.execute('''CREATE TABLE IF NOT EXISTS event_templates (
            id SERIAL PRIMARY KEY, name TEXT NOT NULL, title TEXT NOT NULL,
            description TEXT DEFAULT '', slots TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
        c.execute('''CREATE TABLE IF NOT EXISTS scheduled_events (
            id SERIAL PRIMARY KEY, title TEXT NOT NULL, description TEXT DEFAULT '',
            channel_id TEXT NOT NULL, thread_id TEXT DEFAULT '', message_id TEXT DEFAULT '',
            slots TEXT NOT NULL, scheduled_time TEXT NOT NULL,
            status TEXT DEFAULT 'pending_post', notify_30 INTEGER DEFAULT 0,
            notify_15 INTEGER DEFAULT 0, ping_type TEXT DEFAULT 'none',
            ping_role_id TEXT DEFAULT '', created_by TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
        # Link opcional do evento (ex: planilha de builds) — o site é quem preenche.
        garantir_coluna('scheduled_events', 'link_url', "TEXT DEFAULT ''")
        c.execute('''CREATE TABLE IF NOT EXISTS slot_assignments (
            id SERIAL PRIMARY KEY, scheduled_event_id INTEGER NOT NULL,
            slot_number INTEGER NOT NULL, discord_id TEXT NOT NULL,
            username TEXT NOT NULL, assigned_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(scheduled_event_id, slot_number),
            UNIQUE(scheduled_event_id, discord_id))''')
        # Depois de criar as tabelas: o índice em scheduled_events vinha antes dela,
        # e num banco vazio o erro abortava a transação inteira. O bot não subia
        # sem o site ter criado as tabelas antes (achado ao testar em banco novo).
        # Índices das consultas quentes. As tabelas de preço e energia já tinham;
        # as do fluxo de evento não. thread_id é consultada TODA vez que alguém
        # escreve em qualquer tópico do servidor, e scheduled_event_id a cada
        # inscrição — sem índice é varredura completa. Hoje são poucas centenas de
        # linhas e não muda nada, mas transactions cresce ~29 mil linhas/ano, e
        # quando pesar vai parecer "o bot está lento" sem causa aparente.
        for idx, tbl, col in (
            ('idx_sched_thread',  'scheduled_events',  'thread_id'),
            ('idx_slot_event',    'slot_assignments',  'scheduled_event_id'),
            ('idx_tx_discord',    'transactions',      'discord_id'),
            ('idx_perm_name',     'permissions',       'permission'),
        ):
            try:
                c.execute(f'CREATE INDEX IF NOT EXISTS {idx} ON {tbl} ({col})')
            except Exception as e:
                # Índice ausente degrada desempenho, não quebra nada — não pode
                # impedir o bot de subir.
                print(f'[DB] indice {idx} nao criado: {e!r}', file=sys.stderr)

        # Rastreia o aviso de "membro saiu com saldo positivo" — cada linha vira
        # uma View com custom_id dinâmico (xnm:confiscar:<id>), igual ao padrão de
        # pending_splits. Sem isso, a View de confisco usava custom_id fixo e era
        # registrada com dados vazios no restart, fazendo qualquer clique em
        # qualquer mensagem antiga (de qualquer membro) cair na instância errada.
        c.execute('''CREATE TABLE IF NOT EXISTS member_departures (
            id SERIAL PRIMARY KEY, discord_id TEXT NOT NULL, username TEXT NOT NULL,
            balance REAL DEFAULT 0, status TEXT DEFAULT 'pending',
            channel_id TEXT DEFAULT '', message_id TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
        # REAL guarda ~7 dígitos: um aviso de 123.456.785 virava 123.456.784 e o
        # confisco deixava resto. Só altera se ainda for REAL (DDL tranca a tabela).
        c.execute("""SELECT format_type(atttypid, atttypmod) FROM pg_attribute
                     WHERE attrelid='member_departures'::regclass AND attname='balance'""")
        tipo = c.fetchone()
        if tipo and tipo[0] == 'real':
            c.execute('ALTER TABLE member_departures ALTER COLUMN balance TYPE DOUBLE PRECISION')
        # Quantas verificações CONSECUTIVAS um membro apareceu como "fora da guild"
        # na API do Albion. O auto-purge só rebaixa depois de confirmar mais de uma
        # vez — a API devolve resposta incompleta de vez em quando, e agir na
        # primeira observação já rebaixou gente que estava na guild.
        c.execute('''CREATE TABLE IF NOT EXISTS purge_strikes (
            discord_id TEXT PRIMARY KEY, albion_nick TEXT DEFAULT '',
            strikes INTEGER NOT NULL DEFAULT 0,
            updated_at TIMESTAMP NOT NULL DEFAULT NOW())''')
        # Registro que não pôde ser conferido porque a API do Albion estava fora.
        # Uma linha por pessoa: pedir de novo só troca o nick. Fica no banco pra
        # sobreviver a um reinício do bot até a API voltar.
        c.execute('''CREATE TABLE IF NOT EXISTS registro_fila (
            discord_id TEXT PRIMARY KEY, guild_id TEXT NOT NULL, nick TEXT NOT NULL,
            origem TEXT NOT NULL, pedido_por TEXT NOT NULL, channel_id TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT NOW())''')

        # Imagem da composição de cada evento (23/12/2026). Quem grava é o site;
        # o bot só lê. Criada aqui também para o bot não depender da ordem em
        # que os dois sobem (mesma definição do db.py do site).
        c.execute('''CREATE TABLE IF NOT EXISTS evento_imagem (
            event_id    INTEGER PRIMARY KEY,
            imagem_id   INTEGER NOT NULL
        )''')
        # O que o site mudou num evento que já está no Discord (28/12/2026). Mesma definição
        # do db.py do site; quem lê é o edit_pending_task.
        c.execute('''CREATE TABLE IF NOT EXISTS evento_edicoes (
            id          SERIAL PRIMARY KEY,
            event_id    INTEGER NOT NULL,
            aviso       TEXT NOT NULL,
            avisar      TEXT DEFAULT '',
            imagem      BOOLEAN DEFAULT FALSE,
            renumerou   BOOLEAN DEFAULT FALSE,
            feita       BOOLEAN DEFAULT FALSE,
            criada_em   TIMESTAMPTZ DEFAULT NOW()
        )''')

        for key, value in [
            ('guild_tax','10'),('vendor_tax','5'),('repair_tax','3'),('setup_done','0'),
            ('channel_criar_evento',''),('channel_participar',''),('channel_financeiro',''),
            ('channel_consultar_saldo',''),('channel_logs',''),('channel_saidas_membros',''),
            ('channel_tickets',''),('channel_boas_vindas',''),('category_banco',''),
            ('category_eventos_andamento',''),('category_eventos_finalizados',''),
            ('category_tickets_recrutamento',''),('category_tickets_suporte',''),
            ('category_tickets_saque',''),('category_tickets_recrutamento_finalizado',''),
            ('category_tickets_suporte_finalizado',''),('category_tickets_saque_finalizado',''),
            ('category_eventos_voice',''),('voice_aguardando',''),
            ('site_url','https://xnomercy.com'),
        ]:
            c.execute('INSERT INTO guild_config (key,value) VALUES (%s,%s) ON CONFLICT (key) DO NOTHING', (key, value))

        gravar_permissoes_padrao(c)

        for t, title, msg in [
            ('recrutamento','Recrutamento XnoMercy','Bem-vindo ao recrutamento!\n\n1. Nick no Albion\n2. Build principal\n3. Experiência com HCE/ZvZ/Raid\n4. Por que quer entrar na XnoMercy?'),
            ('suporte','Suporte XnoMercy','Ticket de suporte aberto!\n\nDescreva seu problema. Um membro da liderança irá te ajudar!'),
            ('saque','Solicitar Saque','Solicitação de saque!\n\n1. Nick no Albion\n2. Valor que deseja sacar\n3. Como prefere receber\n\nUse /meu-saldo para ver seu saldo.'),
            # 2ª mensagem do ticket de recrutamento (vai logo depois do painel).
            # Editável no /configurar_ticket "Recrutamento (2ª mensagem)"; "-" desliga.
            # Texto da liderança (26/11; regra 3 de 27/12).
            ('recrutamento_2','⚔️ BEM-VINDO À XNOMERCY! ⚔️',
             '📜 **Atenção às regras:**\n\n'
             '**1.** Se está online, esteja no **Discord, em call**!\n'
             '**2.** Respeite os colegas.\n'
             '**3.** **CTAs** e **transportes** são **obrigatórios**!\n'
             '**4.** Player **inativo** e que não participa de conteúdo será **removido**.\n\n'
             'Bom jogo e bora pra cima! 🔥'),
        ]:
            c.execute('INSERT INTO ticket_messages (ticket_type,title,message) VALUES (%s,%s,%s) ON CONFLICT (ticket_type) DO NOTHING', (t, title, msg))

        c.execute('INSERT INTO welcome_config (id,title,message) VALUES (1,%s,%s) ON CONFLICT (id) DO NOTHING',
                  ('Bem-vindo à XnoMercy!', 'Olá {nome}! Bem-vindo ao servidor da guild **XnoMercy** no Albion Online!\n\nUse /meu-saldo para consultar seu saldo.\n\nNo Mercy, No Retreat!'))

        garantir_contador_eventos(c)
        encerrar_eventos_bug_d1(c)

        conn.commit()
        print('[DB] PostgreSQL inicializado!')
    finally:
        release(conn)
    arredondar_saldos_com_fracao()


# ── Permissões padrão ──────────────────────────────────────────────────────────
# Cada uma entra uma vez só. Eram gravadas de novo a cada boot, e a que a liderança
# tirava com /configurar_permissao voltava no restart (SEG-16, revisão de 12/2026).
# Permissão nova nesta lista entra no próximo boot.
PERMISSOES_PADRAO = (
    ('financial','Líder'),('financial','Vice Líder'),
    ('events','Líder'),('events','Vice Líder'),('events','Officer'),
    ('events','Sub Officer'),('events','Staff'),('events','Puxador de Conteúdo'),
    ('recruit_tickets','Líder'),('recruit_tickets','Vice Líder'),('recruit_tickets','Officer'),
    ('recruit_tickets','Sub Officer'),('recruit_tickets','Staff'),('recruit_tickets','Recrutador'),
    ('support_tickets','Líder'),('support_tickets','Vice Líder'),('support_tickets','Officer'),
    ('support_tickets','Sub Officer'),('support_tickets','Staff'),
    ('saque_tickets','Líder'),('saque_tickets','Vice Líder'),
    ('members','Líder'),('members','Vice Líder'),('members','Officer'),('members','Sub Officer'),
    ('members','Staff'),('members','Recrutador'),('members','Puxador de Conteúdo'),('members','Membro'),
    ('all','Líder'),('all','Vice Líder'),('all','Officer'),('all','Sub Officer'),
    ('all','Staff'),('all','Recrutador'),('all','Puxador de Conteúdo'),('all','Membro'),('all','Forasteiro'),
    ('regear','Líder'),('regear','Vice Líder'),('regear','Regear'),
)
MARCA_PERMISSOES = 'permissoes_padrao'      # no guild_config: as que já entraram


def gravar_permissoes_padrao(c):
    import json
    chaves = {f'{perm}:{role}': (perm, role) for perm, role in PERMISSOES_PADRAO}
    c.execute('SELECT value FROM guild_config WHERE key=%s', (MARCA_PERMISSOES,))
    marca = c.fetchone()
    if marca:
        ja = set(json.loads(marca[0]))
    else:
        # 1ª vez com a marca. Tabela já em uso: o que falta nela foi tirado por
        # alguém, e fica de fora. Tabela vazia é banco novo: entra tudo.
        c.execute('SELECT 1 FROM permissions LIMIT 1')
        ja = set(chaves) if c.fetchone() else set()
    novas = [k for k in chaves if k not in ja]
    for k in novas:
        c.execute('INSERT INTO permissions (permission,role_name) VALUES (%s,%s) ON CONFLICT DO NOTHING', chaves[k])
    if novas or not marca:
        c.execute('INSERT INTO guild_config (key,value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value',
                  (MARCA_PERMISSOES, json.dumps(sorted(ja | set(chaves)), ensure_ascii=False)))


# ── BUG-D8 e DAD-03 (revisão de dezembro) ──────────────────────────────────────
# Cinco saldos ficaram com fração de prata (ex.: 333.333,1111), de divisões de
# julho a outubro, antes de o depósito cortar a fração. Nada cria fração nova, mas
# zerar ou confiscar copiava os centavos para o extrato. Aprovado pela liderança em
# 20/12/2026: arredondar uma vez, com lançamento de acerto.
ACERTO_FRACAO = 'acerto_fracao_2026_12'


def arredondar_saldos_com_fracao():
    """Arredonda os saldos com fração, uma vez só, e lança a diferença no extrato.
    Roda no fim do init_db, em transação própria: se falhar, nada muda, o erro vai
    para o log e a próxima subida tenta de novo.

    A trava põe em fila duas subidas ao mesmo tempo (no deploy, a versão nova liga
    antes de a antiga sair), e a marca entra na mesma transação do acerto: a 2ª,
    quando entra, já vê a marca. Restaurar uma cópia de antes do acerto traz a fração
    de volta sem a marca, e o acerto roda de novo, como deve."""
    conn = None
    try:
        conn = get_connection()
        c = conn.cursor()
        c.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (ACERTO_FRACAO,))
        c.execute('SELECT 1 FROM guild_config WHERE key=%s', (ACERTO_FRACAO,))
        if c.fetchone():
            return
        # FOR UPDATE: um pagamento no mesmo instante espera a vez, e a diferença
        # lançada é a do saldo que foi trocado de verdade.
        c.execute('SELECT discord_id, balance FROM players WHERE balance <> round(balance) '
                  'ORDER BY discord_id FOR UPDATE')
        contas = c.fetchall()
        for discord_id, antigo in contas:
            novo = round(antigo)
            c.execute('UPDATE players SET balance=%s WHERE discord_id=%s', (novo, discord_id))
            _inserir_extrato(c, discord_id, novo - antigo, (
                'adjustment', 'Acerto: saldo arredondado para prata inteira (centavos de divisões antigas)',
                'acerto automático'))
        # O aviso de saída guarda uma cópia do saldo, e o confisco tira no máximo ela.
        c.execute("UPDATE member_departures SET balance=round(balance) "
                  "WHERE status='pending' AND balance <> round(balance)")
        c.execute('INSERT INTO guild_config (key,value) VALUES (%s,%s)',
                  (ACERTO_FRACAO, f'{len(contas)} saldo(s) arredondado(s)'))
        conn.commit()
        if contas:
            print(f'[DB] {len(contas)} saldo(s) com fração arredondado(s), com lançamento no extrato (BUG-D8)')
    except Exception as e:
        print(f'[DB] acerto dos saldos com fração falhou, nada mudou: {e!r}', file=sys.stderr)
    finally:
        release(conn)


# ── BUG-D1 (revisão de dezembro) ───────────────────────────────────────────────
# Os eventos do bot (events) e os do site (scheduled_events) guardam os
# participantes na mesma tabela, event_participants, só pelo número: quem recebeu
# no split do evento #7 do site virava participante do evento #7 do bot. Os do bot
# passam a nascer a partir de 1.000.000, longe dos números do site.
INICIO_EVENTOS_BOT = 1_000_000
# Os 9 eventos do bot que ainda aceitavam /depositar_evento em 19/12/2026, todos
# com o número de um evento do site que tem participantes. Decisão da liderança
# em 20/12: encerrar sem depósito.
EVENTOS_ENCERRADOS_BUG_D1 = (1, 4, 8, 11, 14, 15, 16, 17, 18)
# Os 2 que esperavam aprovação, encerrados para o botão antigo não pagar: o #5 era
# teste, e o #10 (dungeon de 16/08/2026) foi pago por fora (liderança, 22/12).
EVENTOS_PENDENTES_ENCERRADOS = (5, 10)


def garantir_contador_eventos(c):
    """Roda a cada boot: uma restauração (setval no maior id da cópia) traria o
    contador de volta para perto dos números do site."""
    c.execute("SELECT pg_get_serial_sequence('events', 'id')")
    linha = c.fetchone()
    seq = linha[0] if linha else None
    if not seq:
        print('[DB] events.id sem contador (sequence): não consegui garantir o início em '
              f'{INICIO_EVENTOS_BOT} (BUG-D1)', file=sys.stderr)
        return
    c.execute(f'SELECT last_value, is_called FROM {seq}')   # o nome vem do catálogo
    ultimo, chamado = c.fetchone()
    proximo = ultimo + 1 if chamado else ultimo
    c.execute('SELECT COALESCE(MAX(id), 0) FROM events')
    alvo = max(INICIO_EVENTOS_BOT - 1, c.fetchone()[0])
    if proximo <= alvo:
        c.execute('SELECT setval(%s, %s, true)', (seq, alvo))
        print(f'[DB] contador dos eventos do bot: o próximo é o #{alvo + 1} (BUG-D1)')


def encerrar_eventos_bug_d1(c):
    c.execute("UPDATE events SET status='closed', approved_by=%s, approved_at=%s "
              "WHERE (id = ANY(%s) AND status IN ('active', 'finished')) "
              "OR (id = ANY(%s) AND status = 'pending') RETURNING id",
              ('encerrado sem depósito (revisão 12/2026, BUG-D1)', datetime.now().isoformat(),
               list(EVENTOS_ENCERRADOS_BUG_D1), list(EVENTOS_PENDENTES_ENCERRADOS)))
    ids = sorted(r[0] for r in c.fetchall())
    if ids:
        print(f'[DB] {len(ids)} evento(s) antigo(s) do bot encerrado(s) sem depósito (BUG-D1): '
              + ', '.join(f'#{i}' for i in ids))


# ── Config ─────────────────────────────────────────────────────────────────────
def get_config(key, estrito=False):
    """estrito=True: erro de banco PROPAGA em vez de virar ''. Usado nas taxas
    do depósito: '' virava o padrão (10/5) e a divisão ia pra aprovação com a
    taxa errada e cara de normal (revisão de 29/10, B-17)."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT value FROM guild_config WHERE key=%s', (key,))
        row = c.fetchone()
        return row[0] if row else ''
    except Exception as e:
        print(f'[get_config] {key}: {e!r}', file=sys.stderr)
        if estrito:
            raise
        return ''
    finally:
        release(conn)

def set_config(key, value):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('INSERT INTO guild_config (key,value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value=%s', (key, value, value))
        conn.commit()
    finally:
        release(conn)

def save_guild_config(config_dict):
    conn = get_connection()
    try:
        c = conn.cursor()
        for key, value in config_dict.items():
            c.execute('INSERT INTO guild_config (key,value) VALUES (%s,%s) ON CONFLICT (key) DO UPDATE SET value=%s', (key, value, value))
        conn.commit()
    finally:
        release(conn)


# ── Permissions ────────────────────────────────────────────────────────────────
def get_saldos_divergentes():
    """Jogadores cujo saldo não bate com a soma do próprio extrato.

    Devolve [(discord_id, username, saldo, extrato, diferenca)], ou None se não
    deu pra ler (mesma convenção do get_permission_roles: None é "não sei", que
    é diferente de "está tudo certo").

    Existe por causa da auditoria de 08/08/2026, que encontrou centenas de milhões
    de prata sem lastro no extrato — dinheiro que ESTÁ nas contas certas, mas cuja
    entrada nunca foi lançada. Duas origens, e a aritmética fechou exata:

      - a conta do banco da guild, alimentada por fora (quase tudo)
      - 11 pessoas com a mesma diferença, uma operação que nunca virou lançamento

    Não havia nada que percebesse isso: só o test_regressao cobre o caminho do
    split, e o que furou não passou por lá. Uma conta que não fecha é a única
    checagem que pega buraco que ninguém previu — inclusive os que ainda não
    existem."""
    tesouraria = contas_tesouraria()
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('''
            SELECT p.discord_id, p.username, p.balance,
                   COALESCE(SUM(t.amount), 0),
                   p.balance - COALESCE(SUM(t.amount), 0)
            FROM players p
            LEFT JOIN transactions t ON t.discord_id = p.discord_id
            GROUP BY p.discord_id, p.username, p.balance
            HAVING ABS(p.balance - COALESCE(SUM(t.amount), 0)) >= 1
            ORDER BY ABS(p.balance - COALESCE(SUM(t.amount), 0)) DESC''')
        # Filtra em Python, nao no SQL: a lista de tesouraria e' minuscula e o
        # filtro no HAVING obrigaria a montar placeholders pra uma lista que
        # pode estar vazia — caso em que `NOT IN ()` e' erro de sintaxe.
        return [(r[0], r[1], float(r[2]), float(r[3]), float(r[4]))
                for r in c.fetchall() if str(r[0]) not in tesouraria]
    except Exception as e:
        print(f'[get_saldos_divergentes] {e!r}', file=sys.stderr)
        return None
    finally:
        release(conn)


# Contas que divergem POR NATUREZA e nao devem ser cobradas pela conciliacao.
# O caso concreto e a conta do banco da guild: os pagamentos saindo dela sao
# lancados, mas as entradas vem de loot depositado dentro do jogo, fora do
# sistema. Ela nunca vai fechar enquanto for alimentada assim, e um aviso que
# sempre toca e igual a um aviso desligado — foi por isso que a linha de base
# de "divergencias conhecidas" existe, e a conta do banco entupia ela sozinha
# com 804 milhoes dos 811 do total.
#
# Marcar como tesouraria NAO esconde o numero: ela sai da conciliacao diaria,
# nao do banco. Quem quiser ver continua vendo pelo extrato dela.
CHAVE_TESOURARIA = 'contas_tesouraria'


def contas_tesouraria() -> set:
    """IDs das contas fora da conciliacao. Conjunto vazio se nao houver ou se
    a leitura falhar — errar pra 'cobra de todo mundo' e' o lado seguro: no pior
    caso aparece um aviso a mais, nunca um a menos."""
    import json
    bruto = get_config(CHAVE_TESOURARIA)
    if not bruto:
        return set()
    try:
        return {str(x) for x in json.loads(bruto)}
    except (ValueError, TypeError):
        print('[contas_tesouraria] lista ilegivel, tratando como vazia')
        return set()


def get_permission_roles(permission):
    """Cargos que têm essa permissão, ou None se não deu pra ler.

    O None não é frescura: `[]` significa "nenhum cargo tem essa permissão", e
    quem chama usa isso pra NEGAR acesso. Devolver `[]` num erro de banco fazia
    "não consegui ler" virar "ninguém pode" — e o permissions.py cacheava esse
    vazio por 5 minutos, então um deadlock de um segundo trancava a liderança
    fora de todo comando até o cache expirar, já com o banco de pé de novo.

    O `except` do permissions._cargos existia justamente pra evitar isso e nunca
    chegava a rodar: a exceção morria aqui, um andar abaixo dele."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT role_name FROM permissions WHERE permission=%s', (permission,))
        return [r[0] for r in c.fetchall()]
    except Exception as e:
        print(f'[get_permission_roles] {e!r}', file=sys.stderr)
        return None
    finally:
        release(conn)

def add_permission_role(permission, role_name):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('INSERT INTO permissions (permission,role_name) VALUES (%s,%s) ON CONFLICT DO NOTHING', (permission, role_name))
        conn.commit()
    finally:
        release(conn)

def remove_permission_role(permission, role_name):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('DELETE FROM permissions WHERE permission=%s AND role_name=%s', (permission, role_name))
        conn.commit()
    finally:
        release(conn)

def get_all_permissions():
    """{permissão: [cargos]}, para o /ver_permissoes; None se o banco falhar."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT permission, role_name FROM permissions ORDER BY permission')
        result = {}
        for row in c.fetchall():
            result.setdefault(row[0], []).append(row[1])
        return result
    except Exception as e:
        print(f'[get_all_permissions] {e!r}', file=sys.stderr)
        return None
    finally:
        release(conn)


# ── Players ────────────────────────────────────────────────────────────────────
def ensure_player(discord_id, username):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('INSERT INTO players (discord_id,username) VALUES (%s,%s) ON CONFLICT (discord_id) DO UPDATE SET username=%s', (discord_id, username, username))
        conn.commit()
    finally:
        release(conn)

def get_player(discord_id):
    """None se esse discord_id nunca teve registro no banco — usado pra permitir
    ações de saldo (zerar/pagar) em quem já SAIU do servidor, contanto que já
    tenha interagido com o banco antes (senão qualquer ID digitado errado passaria)."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT discord_id, username, balance FROM players WHERE discord_id=%s', (discord_id,))
        row = c.fetchone()
        return {'discord_id': row[0], 'username': row[1], 'balance': float(row[2])} if row else None
    except Exception as e:
        print(f'[get_player] {e!r}', file=sys.stderr)
        return None
    finally:
        release(conn)

def buscar_jogador_por_nome(termo, limite=10):
    """Acha jogador pelo NOME, inclusive quem ja saiu do Discord.

    Existe porque o /extrato_membro pedia `discord.Member`, e o seletor do Discord
    so lista quem esta no servidor AGORA. Quem saiu some do seletor — e e'
    justamente de quem se quer o extrato: pra saber quanto recebeu antes de sair,
    conferir print de pagamento, fechar auditoria.

    Busca com ILIKE %termo% de proposito, nao igualdade. Dois motivos:

      1. o nome guardado as vezes carrega o prefixo do cargo do Discord
         ("[NM] pedra222"), entao igualdade com "pedra222" nao acharia nada;
      2. quem procura raramente lembra o nome exato com maiuscula e numero.

    Ordena os que COMECAM com o termo primeiro: procurando "pedra", o "pedra222"
    vem antes de "xxpedraxx".
    """
    termo = (termo or '').strip()
    if len(termo) < 2:
        return []
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT discord_id, username, balance FROM players "
                  "WHERE username ILIKE %s "
                  "ORDER BY (username ILIKE %s) DESC, username LIMIT %s",
                  (f'%{termo}%', f'{termo}%', limite))
        return [{'discord_id': r[0], 'username': r[1], 'balance': float(r[2] or 0)}
                for r in c.fetchall()]
    except Exception as e:
        # Devolver [] mudo faria "nao achei ninguem" e "o banco caiu" virarem a
        # mesma resposta na tela. Quem chama distingue pelo None.
        print(f'[buscar_jogador_por_nome] {termo!r}: {e!r}', file=sys.stderr)
        return None
    finally:
        release(conn)


def rastrear_discord_id(discord_id):
    """Tudo que o banco sabe sobre um discord_id, pra responder "quem era esse?".

    Um id aparece sozinho em auditoria (participante de split que nao esta mais no
    servidor, linha de extrato antiga) e nao ha de onde tirar o nome: quem saiu do
    Discord some da API, e o snowflake so entrega a data de criacao da conta.

    Mas o nome fica GRAVADO em varias tabelas no momento em que a acao aconteceu.
    Esta funcao varre todas de uma vez e devolve o que achar — inclusive nomes
    diferentes, que e' informacao e nao ruido: quem trocou de nick aparece com os
    dois, e isso costuma ser justamente o que a pessoa esta tentando descobrir.

    Uma consulta por tabela, mas e' um comando manual de lideranca — nao esta em
    caminho quente.
    """
    achados = {'discord_id': str(discord_id), 'nomes': [], 'fontes': {}}
    conn = get_connection()
    try:
        c = conn.cursor()
        consultas = [
            ('players', 'SELECT username, balance FROM players WHERE discord_id=%s'),
            ('transactions',
             # HAVING: sem ele o zero voltava como uma linha, e quem não tem nada
             # aparecia em "transactions" em vez de "Nenhum registro no banco".
             'SELECT COUNT(*), MIN(created_at), MAX(created_at), SUM(amount) '
             'FROM transactions WHERE discord_id=%s HAVING COUNT(*) > 0'),
            ('member_departures',
             'SELECT username, status, balance FROM member_departures '
             'WHERE discord_id=%s ORDER BY id DESC LIMIT 3'),
            ('event_participants',
             'SELECT username, COUNT(*) FROM event_participants WHERE discord_id=%s '
             'GROUP BY username'),
            ('slot_assignments',
             'SELECT username, COUNT(*) FROM slot_assignments WHERE discord_id=%s '
             'GROUP BY username'),
            ('tickets',
             'SELECT username, COUNT(*) FROM tickets WHERE discord_id=%s GROUP BY username'),
            ('purge_strikes',
             'SELECT albion_nick, strikes FROM purge_strikes WHERE discord_id=%s'),
        ]
        falhou = False
        for tabela, sql in consultas:
            try:
                c.execute(sql, (str(discord_id),))
                linhas = [r for r in c.fetchall() if r and any(x is not None for x in r)]
                if linhas:
                    achados['fontes'][tabela] = linhas
                    for r in linhas:
                        n = r[0]
                        if isinstance(n, str) and n.strip() and n not in achados['nomes']:
                            achados['nomes'].append(n.strip())
            except Exception as e:
                # Tabela que nao existe mais (ou coluna renomeada) nao pode derrubar
                # a busca inteira — registra e segue pras outras. O rollback e' o que
                # deixa seguir: sem ele o Postgres recusava todas as seguintes.
                print(f'[rastrear] {tabela}: {e!r}', file=sys.stderr)
                if getattr(conn, '_morta', False):
                    raise
                conn.rollback()
                falhou = True
        # Sem ler tudo, nao da' pra afirmar que nao ha registro nenhum.
        return None if falhou and not achados['fontes'] else achados
    except Exception as e:
        print(f'[rastrear_discord_id] {e!r}', file=sys.stderr)
        return None
    finally:
        release(conn)


def get_player_balance(discord_id):
    """PROPAGA a exceção de propósito (não devolve 0.0 em erro).

    Devolver 0.0 numa falha tornava "deu erro" indistinguível de "não tem
    prata". O caso grave era on_member_remove: ele lê o saldo e faz
    `if balance <= 0: return`, então uma falha de banco na hora exata em que
    alguém saía do servidor cancelava o aviso de saída com saldo positivo e o
    confisco nunca começava — em silêncio total. Quem chama trata o erro."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT balance FROM players WHERE discord_id=%s', (discord_id,))
        row = c.fetchone()
        return float(row[0]) if row else 0.0
    finally:
        release(conn)

def get_player_balance_display(discord_id):
    """Versão pra EXIBIÇÃO: devolve (ok, valor).

    Em rodapé de embed e mensagem de confirmação, deixar a exceção subir
    quebraria a resposta inteira do comando por causa de um número decorativo.
    Mas mostrar 0 numa falha é pior ainda — parece saldo zerado de verdade.
    Então quem exibe usa isto e escreve "indisponível" quando ok=False; quem
    DECIDE algo usa get_player_balance e trata o erro."""
    try:
        return True, get_player_balance(discord_id)
    except Exception as e:
        print(f'[get_player_balance_display] {discord_id}: {e!r}', file=sys.stderr)
        return False, 0.0

def get_player_rank(discord_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT discord_id FROM players WHERE balance > 0 ORDER BY balance DESC')
        for i, row in enumerate(c.fetchall(), 1):
            if row[0] == discord_id:
                return i
        return 0
    except Exception as e:
        print(f'[get_player_rank] {e!r}', file=sys.stderr)
        return 0
    finally:
        release(conn)

def get_player_transactions(discord_id, limit=15):
    """Últimas transações do jogador — a tabela `transactions` já registra tudo
    (valor, motivo, quem fez, quando) desde sempre, mas até agora não existia
    NENHUMA tela (bot ou site) que mostrasse isso pro próprio membro nem pra
    gestão auditar. created_at é TEXT (CURRENT_TIMESTAMP), por isso o cast
    explícito pra ordenar corretamente."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('''SELECT amount, type, description, created_by, created_at
                     FROM transactions WHERE discord_id=%s
                     ORDER BY NULLIF(created_at, '')::timestamptz DESC NULLS LAST LIMIT %s''', (discord_id, limit))
        return [{'amount': float(r[0]), 'type': r[1], 'description': r[2],
                  'created_by': r[3], 'created_at': r[4]} for r in c.fetchall()]
    finally:
        release(conn)


# ── Saldo + extrato na MESMA transacao ────────────────────────────────────────
# Achado na revisao de 20/08/2026.
#
# Todo lugar que mexe em prata fazia isto:
#
#     update_player_balance(...)   -> abre conexao, UPDATE, COMMIT, devolve
#     add_transaction(...)         -> abre OUTRA conexao, INSERT, COMMIT
#
# Duas transacoes independentes. Se a segunda falha — deadlock, pool esgotado,
# conexao caida, tudo isso ja aconteceu aqui — a prata ja mudou de valor e o
# extrato nao tem registro nenhum de por que. O saldo para de bater com a soma
# das transacoes, e nao ha como descobrir depois qual dos dois esta certo.
#
# E' exatamente o formato das 12 divergencias que a auditoria do Oseias achou.
#
# O detalhe cruel: varias dessas funcoes ganharam, ao longo do mes, um comentario
# explicando que sao atomicas — o debit_player_balance confere e debita numa
# query so. Isso e' verdade e nao adianta aqui: protege contra dois lideres ao mesmo tempo, nao contra o extrato
# ficar pra tras. Era a atomicidade certa no lugar errado.
#
# Agora o INSERT do extrato entra ANTES do commit, na mesma transacao. Se ele
# falhar, o release() faz rollback e o saldo volta ao que era: ou as duas coisas
# acontecem, ou nenhuma.

def _inserir_extrato(c, discord_id, amount, extrato):
    """INSERT do extrato usando o cursor de QUEM CHAMOU — de proposito.

    Receber o cursor e' o que faz a coisa toda funcionar: a linha do extrato
    entra na mesma transacao do UPDATE do saldo. Se esta funcao abrisse a
    propria conexao, voltariamos ao problema que ela existe pra resolver.
    """
    tipo, descricao, autor = extrato
    c.execute('INSERT INTO transactions (discord_id,amount,type,description,created_by) '
              'VALUES (%s,%s,%s,%s,%s)',
              (discord_id, amount, tipo, descricao, autor))


def update_player_balance(discord_id, username, amount, extrato=None):
    """Soma `amount` ao saldo. Com `extrato=(tipo, descricao, autor)`, grava a
    linha do extrato na MESMA transacao (ver o bloco acima)."""
    ensure_player(discord_id, username)
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('UPDATE players SET balance=balance+%s WHERE discord_id=%s', (amount, discord_id))
        if amount > 0:
            c.execute('UPDATE players SET total_earned=total_earned+%s WHERE discord_id=%s', (amount, discord_id))
        if extrato:
            _inserir_extrato(c, discord_id, amount, extrato)
        conn.commit()
    finally:
        release(conn)

def debit_player_balance(discord_id, username, amount, extrato=None):
    """Debita SÓ se houver saldo suficiente, tudo numa query atômica. Retorna o
    novo saldo, ou None se não tinha saldo (nada foi alterado).

    A versão ingênua (ler saldo -> comparar em Python -> update) deixa uma janela
    onde dois Líderes pagando a mesma pessoa ao mesmo tempo passam os dois pela
    checagem e o saldo fica NEGATIVO. O `AND balance >= %s` fecha essa janela:
    quem chegar depois não encontra linha pra atualizar e recebe None."""
    ensure_player(discord_id, username)
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('UPDATE players SET balance=balance-%s WHERE discord_id=%s AND balance >= %s RETURNING balance',
                  (amount, discord_id, amount))
        row = c.fetchone()
        # So grava extrato se debitou de verdade: sem linha atualizada, nao havia
        # saldo e nada aconteceu.
        if row and extrato:
            _inserir_extrato(c, discord_id, -amount, extrato)
        conn.commit()
        return float(row[0]) if row else None
    finally:
        release(conn)

def transfer_balance(from_id, from_name, to_id, to_name, amount, note=''):
    """Move prata de um player pro outro numa ÚNICA transação.

    Retorna (ok, saldo_novo_do_remetente). ok=False quando não havia saldo
    suficiente (nada é alterado).

    Tudo — débito, crédito e os dois registros no extrato — vai num commit só,
    com rollback se qualquer passo falhar. Se fosse feito com as funções
    separadas (debit_player_balance + update_player_balance), cada uma faz seu
    próprio commit: uma falha entre elas debitaria o remetente sem creditar
    ninguém, e a prata simplesmente sumia do sistema sem rastro.
    """
    ensure_player(from_id, from_name)
    ensure_player(to_id, to_name)
    conn = get_connection()
    try:
        c = conn.cursor()
        # `AND balance >= %s` na mesma query = checagem e débito atômicos: duas
        # transferências simultâneas do mesmo remetente não conseguem as duas
        # passar e deixar o saldo negativo.
        c.execute('UPDATE players SET balance=balance-%s WHERE discord_id=%s AND balance >= %s RETURNING balance',
                  (amount, from_id, amount))
        row = c.fetchone()
        if not row:
            conn.rollback()
            return False, None
        novo_saldo = float(row[0])

        # Só o saldo: transferência não é ganho de quem recebe. Somava no
        # total_earned, e a mesma prata contava duas vezes no ranking — quem
        # mandou já tinha ganho (revisão de 12/2026, BUG-D6).
        c.execute('UPDATE players SET balance=balance+%s WHERE discord_id=%s', (amount, to_id))

        desc_out = f'Transferência para {to_name}' + (f' — {note}' if note else '')
        desc_in  = f'Transferência de {from_name}' + (f' — {note}' if note else '')
        c.execute("INSERT INTO transactions (discord_id, amount, type, description, created_by) "
                  "VALUES (%s, %s, 'transfer_out', %s, %s)", (from_id, -amount, desc_out, from_name))
        c.execute("INSERT INTO transactions (discord_id, amount, type, description, created_by) "
                  "VALUES (%s, %s, 'transfer_in', %s, %s)", (to_id, amount, desc_in, from_name))

        conn.commit()
        return True, novo_saldo
    except Exception:
        desfazer(conn)
        raise
    finally:
        release(conn)

def _travar_saldo(c, discord_id):
    """Espera quem estiver mexendo neste saldo e segura a linha até o commit. O UPDATE sozinho também
    espera, mas o `old` dele traz o saldo de antes do outro lançamento, e o extrato não batia (22/12)."""
    c.execute('SELECT 1 FROM players WHERE discord_id=%s FOR UPDATE', (discord_id,))


def get_all_balances():
    """Quem tem saldo, do maior para o menor; None se o banco falhar."""
    conn = get_connection()
    try:
        c = conn.cursor()
        # >= 0.5 e não > 0: saldo fracionário antigo (ex: 0,4 de prata, sobra de
        # divisão de split antes do arredondamento) passava no "> 0" mas era exibido
        # como "0 prata", parecendo que a lista mostrava gente sem saldo.
        c.execute('SELECT discord_id, username, balance FROM players WHERE balance >= 0.5 ORDER BY balance DESC')
        return [{'discord_id': r[0], 'username': r[1], 'balance': r[2]} for r in c.fetchall()]
    except Exception as e:
        print(f'[get_all_balances] {e!r}', file=sys.stderr)
        return None
    finally:
        release(conn)


# ── Events ─────────────────────────────────────────────────────────────────────
EVENT_KEYS = ['id','guild_id','channel_id','voice_channel_id','creator_id','creator_name',
              'title','status','total_value','repair_value','net_value','approved_by',
              'approved_at','created_at','finished_at']

def create_event(guild_id, creator_id, creator_name, title):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('INSERT INTO events (guild_id,creator_id,creator_name,title) VALUES (%s,%s,%s,%s) RETURNING id',
                  (guild_id, creator_id, creator_name, title))
        eid = c.fetchone()[0]
        conn.commit()
        return eid
    finally:
        release(conn)

def get_event(event_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT * FROM events WHERE id=%s', (event_id,))
        return _row_to_dict(c.fetchone(), EVENT_KEYS)
    finally:
        release(conn)

def get_event_by_channel(channel_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT * FROM events WHERE channel_id=%s ORDER BY id DESC LIMIT 1', (channel_id,))
        return _row_to_dict(c.fetchone(), EVENT_KEYS)
    finally:
        release(conn)

def get_active_events(guild_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM events WHERE guild_id=%s AND status='active' ORDER BY id DESC", (guild_id,))
        return [_row_to_dict(r, EVENT_KEYS) for r in c.fetchall()]
    finally:
        release(conn)

def update_event_channel(event_id, channel_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('UPDATE events SET channel_id=%s WHERE id=%s', (channel_id, event_id))
        conn.commit()
    finally:
        release(conn)

def update_event_voice(event_id, voice_channel_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('UPDATE events SET voice_channel_id=%s WHERE id=%s', (voice_channel_id, event_id))
        conn.commit()
    finally:
        release(conn)

def finish_event(event_id):
    """Encerra só o evento ainda ativo; True para quem encerrou. Sem a condição, o segundo clique em
    Finalizar refazia tudo, e um atrasado tirava da aprovação o depósito já enviado."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE events SET status='finished', finished_at=%s WHERE id=%s AND status='active'",
                  (datetime.now().isoformat(), event_id))
        encerrou = c.rowcount > 0
        conn.commit()
        return encerrou
    finally:
        release(conn)

def deposit_event(event_id, total, repair, net):
    """UPDATE condicional (WHERE status IN ('active','finished')) — mesmo padrão
    atômico do approve_event/reject_event. Sem isso, /depositar_evento chamado duas
    vezes quase simultâneas (retry do Discord, ou dois puxadores no mesmo canal)
    lia o status 'active' nos dois antes de qualquer um gravar, e ambos passavam a
    checagem e postavam sua PRÓPRIA mensagem de aprovação (valores podendo divergir
    se o valor digitado mudou entre as duas chamadas) — confuso pra quem aprova, e
    arriscava aprovar o valor errado por engano. Quem vence a corrida recebe o número
    do envio (1, e um a mais a cada recusa); quem perde, 0. O número vai na mensagem do
    #financeiro, e só a do envio atual aprova ou recusa."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE events SET status='pending', total_value=%s, repair_value=%s, net_value=%s "
                   "WHERE id=%s AND status IN ('active','finished') RETURNING recusas + 1",
                   (total, repair, net, event_id))
        envio = c.fetchone()
        conn.commit()
        return envio[0] if envio else 0
    finally:
        release(conn)

def undo_deposit_event(event_id, status_anterior):
    """Desfaz o deposit_event quando a mensagem de aprovação não chegou ao
    #financeiro — sem ela não há botão pra aprovar e o evento ficava preso
    em 'pending' (B-06). Só mexe se ainda está pendente."""
    if status_anterior not in ('active', 'finished'):
        status_anterior = 'finished'
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE events SET status=%s WHERE id=%s AND status='pending'",
                  (status_anterior, event_id))
        conn.commit()
        return c.rowcount > 0
    finally:
        release(conn)

def approve_event(event_id, approved_by, envio):
    """
    UPDATE condicional (WHERE status='pending') — atômico no Postgres, fecha a
    janela de corrida onde 2 cliques quase simultâneos no botão "Aprovar" passavam
    os dois pela checagem de status antes de qualquer um gravar, dobrando a prata
    creditada. Retorna True só se ESTE chamador venceu a corrida (rowcount==1).
    `envio` é o número que o deposit_event deu: a mensagem de um envio já recusado não
    paga o seguinte, que tem outros valores.
    """
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE events SET status='approved', approved_by=%s, approved_at=%s "
                   "WHERE id=%s AND status='pending' AND recusas + 1 = %s",
                   (approved_by, datetime.now().isoformat(), event_id, envio))
        won = c.rowcount > 0
        conn.commit()
        return won
    finally:
        release(conn)

def reject_event(event_id, envio):
    """Devolve o evento para 'finished': o puxador corrige e envia de novo, como o split
    recusado no site (liderança, 22/12/2026). Ficava 'rejected' para sempre, e para pagar era
    preciso criar outro. Mesmo padrão condicional do approve_event."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE events SET status='finished', recusas = recusas + 1 "
                   "WHERE id=%s AND status='pending' AND recusas + 1 = %s", (event_id, envio))
        won = c.rowcount > 0
        conn.commit()
        return won
    finally:
        release(conn)


# ── Participants ───────────────────────────────────────────────────────────────
PART_KEYS = ['id','event_id','discord_id','username','share']

def add_event_participant(event_id, discord_id, username, weight=100.0):
    """Retorna True (inserido), False (já existia, username atualizado) ou None
    (falha real — conexão caiu, dado inválido etc). Antes qualquer exceção virava
    silenciosamente um UPDATE como se fosse "já existia", mascarando erro de verdade."""
    conn = get_connection()
    try:
        c = conn.cursor()
        try:
            c.execute('INSERT INTO event_participants (event_id,discord_id,username,share) VALUES (%s,%s,%s,%s)', (event_id, discord_id, username, weight))
            conn.commit()
            return True
        except Exception as e:
            conn.rollback()
            if not violacao_de_unicidade(e):
                print(f'[add_event_participant] erro real (não é duplicata): {e!r}', file=sys.stderr)
                return None
            c.execute('UPDATE event_participants SET username=%s WHERE event_id=%s AND discord_id=%s', (username, event_id, discord_id))
            conn.commit()
            return False
    finally:
        release(conn)

def get_event_participants(event_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT * FROM event_participants WHERE event_id=%s', (event_id,))
        return [_row_to_dict(r, PART_KEYS) for r in c.fetchall()]
    finally:
        release(conn)

def set_participant_weight(event_id, discord_id, weight):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('UPDATE event_participants SET share=%s WHERE event_id=%s AND discord_id=%s', (weight, event_id, discord_id))
        conn.commit()
    finally:
        release(conn)


# ── Transactions ───────────────────────────────────────────────────────────────
def add_transaction(discord_id, amount, type_, description, created_by=''):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('INSERT INTO transactions (discord_id,amount,type,description,created_by) VALUES (%s,%s,%s,%s,%s)', (discord_id, amount, type_, description, created_by))
        conn.commit()
    finally:
        release(conn)


# ── Tickets ────────────────────────────────────────────────────────────────────
def get_ticket_message(ticket_type):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT ticket_type, title, message FROM ticket_messages WHERE ticket_type=%s', (ticket_type,))
        row = c.fetchone()
        return {'ticket_type': row[0], 'title': row[1], 'message': row[2]} if row else None
    except Exception as e:
        print(f'[get_ticket_message] {e!r}', file=sys.stderr)
        return None
    finally:
        release(conn)

def set_ticket_message(ticket_type, title, message):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('INSERT INTO ticket_messages (ticket_type,title,message) VALUES (%s,%s,%s) ON CONFLICT (ticket_type) DO UPDATE SET title=%s, message=%s', (ticket_type, title, message, title, message))
        conn.commit()
    finally:
        release(conn)

def close_ticket_db(channel_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE tickets SET status='closed' WHERE channel_id=%s", (channel_id,))
        conn.commit()
    finally:
        release(conn)

def reopen_ticket_db(channel_id):
    """Volta o ticket pra 'open'. Devolve False se a pessoa ja tem outro aberto.

    O indice parcial unico (discord_id, ticket_type) WHERE status='open' e' quem
    decide: se o dono ja abriu outro ticket do mesmo tipo depois deste ser
    fechado, reabrir criaria dois abertos e o UPDATE viola a restricao. Melhor
    recusar aqui do que deixar o banco em estado que a reserva nao previu."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE tickets SET status='open' WHERE channel_id=%s AND status='closed'",
                  (channel_id,))
        ok = c.rowcount > 0
        conn.commit()
        return ok
    except Exception as e:
        desfazer(conn)
        print(f'[reopen_ticket_db] {channel_id}: {e!r}', file=sys.stderr)
        return False
    finally:
        release(conn)


def get_closed_tickets():
    """Tickets fechados, pro /arquivar saber quais canais apagar; None se o banco falhar."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT channel_id, username, ticket_type FROM tickets "
                  "WHERE status='closed' AND channel_id <> '' ORDER BY id")
        return [{'channel_id': r[0], 'username': r[1], 'ticket_type': r[2]}
                for r in c.fetchall()]
    except Exception as e:
        print(f'[get_closed_tickets] {e!r}', file=sys.stderr)
        return None
    finally:
        release(conn)


def delete_tickets(channel_ids):
    """Apaga os registros dos tickets arquivados. Devolve quantos saíram."""
    if not channel_ids:
        return 0
    conn = get_connection()
    try:
        c = conn.cursor()
        ph = ','.join(['%s'] * len(channel_ids))
        c.execute(f'DELETE FROM tickets WHERE channel_id IN ({ph})', list(channel_ids))
        n = c.rowcount
        conn.commit()
        return n
    except Exception as e:
        desfazer(conn)
        print(f'[delete_tickets] {e!r}', file=sys.stderr)
        return 0
    finally:
        release(conn)


def get_ticket_type_by_channel(channel_id):
    """Tipo real do ticket, registrado no banco na criação — usado no fechamento
    em vez de adivinhar pelo nome do canal (que quebra se alguém renomear)."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT ticket_type FROM tickets WHERE channel_id=%s', (channel_id,))
        row = c.fetchone()
        return row[0] if row else None
    except Exception as e:
        print(f'[get_ticket_type_by_channel] {e!r}', file=sys.stderr)
        return None
    finally:
        release(conn)

def get_open_ticket(discord_id, ticket_type):
    """PROPAGA a exceção (não devolve None em erro).

    Devolver None numa falha significava "não tem ticket aberto", e quem chamava
    seguia criando outro. Erro de banco virava ticket duplicado."""
    conn = get_connection()
    try:
        c = conn.cursor()
        if ticket_type == 'regear':
            # O que bloqueia o regear é o pedido ainda sendo montado, não qualquer aberto.
            ch = regear_em_montagem(c, discord_id)
            return {'channel_id': ch} if ch else None
        c.execute("SELECT channel_id FROM tickets WHERE discord_id=%s AND ticket_type=%s AND status='open'", (discord_id, ticket_type))
        row = c.fetchone()
        return {'channel_id': row[0]} if row else None
    finally:
        release(conn)


_SQL_REGEAR_MONTANDO = (
    "SELECT t.channel_id FROM tickets t LEFT JOIN regear_pedidos p ON p.channel_id = t.channel_id "
    "WHERE t.discord_id = %s AND t.ticket_type = 'regear' AND t.status = 'open' "
    # Reserva em andamento, ticket sem pedido ainda, ou pedido não enviado.
    "AND (t.channel_id LIKE 'reservando:%%' OR p.id IS NULL OR p.status IN ('montando', 'recusado')) "
    "ORDER BY t.id LIMIT 1")


def regear_em_montagem(c, discord_id):
    """channel_id do ticket de regear desta pessoa que ainda não foi enviado, ou None."""
    c.execute(_SQL_REGEAR_MONTANDO, (str(discord_id),))
    r = c.fetchone()
    return r[0] if r else None


def reservar_ticket(discord_id, username, ticket_type):
    """Reserva a vaga do ticket ANTES de criar o canal. Devolve o id ou None.

    Antes o fluxo era: consultar se já tem ticket aberto -> criar o canal no
    Discord -> gravar no banco. Entre a consulta e a gravação havia um await de
    rede de 200-500ms, e o botão não deferia — então quem clicava não via nada
    acontecer e clicava de novo, que é o gatilho natural. Os dois cliques
    passavam pela consulta e nasciam DOIS canais; o banco só ficava com o
    último, e o primeiro virava canal órfão que o botão Fechar não reconhecia.

    O índice parcial único abaixo faz o banco decidir: a segunda reserva viola a
    restrição e volta None, sem precisar de lock na aplicação."""
    conn = get_connection()
    try:
        c = conn.cursor()
        if ticket_type == 'regear' and regear_em_montagem(c, discord_id):
            # Regear: pode ter vários abertos, mas só UM sendo montado. A morte
            # nova entra no pedido que ainda não foi enviado (aceita várias builds).
            return None
        # O índice único é criado no init_db, NÃO aqui. Se ele falhar (porque já
        # existem duplicados de antes da correção), tickets continuam funcionando
        # sem a proteção de corrida — degradado, não quebrado. Criar aqui faria
        # a falha do índice bloquear TODA abertura de ticket.
        #
        # channel_id é UNIQUE na tabela, então a reserva não pode usar '' — dois
        # usuários reservando ao mesmo tempo colidiriam entre si. O marcador leva
        # o dono e o tipo, e o índice parcial acima já garante que não existem
        # dois abertos do mesmo par.
        c.execute("INSERT INTO tickets (channel_id, discord_id, username, ticket_type, status) "
                  "VALUES (%s, %s, %s, %s, 'open') RETURNING id",
                  (f'{RESERVA_PREFIXO}{discord_id}:{ticket_type}', discord_id, username, ticket_type))
        tid = c.fetchone()[0]
        conn.commit()
        return tid
    except Exception as e:
        desfazer(conn)
        # Mesma separação do assign_slot: só a colisão no índice é "já tem um
        # aberto". Sem isso, banco fora do ar fazia a pessoa ler "Você já tem um
        # ticket aberto" sem ter nenhum — e ela não teria como abrir.
        if violacao_de_unicidade(e):
            print(f'[reservar_ticket] {discord_id}/{ticket_type}: ja tem um aberto')
            return None
        print(f'[reservar_ticket] {discord_id}/{ticket_type}: {e!r}', file=sys.stderr)
        return 'erro'
    finally:
        release(conn)


def confirmar_ticket(ticket_id, channel_id):
    """Preenche o channel_id depois que o canal foi criado de verdade."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('UPDATE tickets SET channel_id=%s WHERE id=%s', (str(channel_id), ticket_id))
        conn.commit()
        return c.rowcount > 0
    except Exception as e:
        print(f'[confirmar_ticket] {e!r}', file=sys.stderr)
        return False
    finally:
        release(conn)


def cancelar_reserva_ticket(ticket_id):
    """Libera a reserva quando a criação do canal falhou — senão a pessoa ficaria
    permanentemente sem conseguir abrir esse tipo de ticket."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('DELETE FROM tickets WHERE id=%s AND channel_id LIKE %s',
                  (ticket_id, RESERVA_PREFIXO + '%'))
        conn.commit()
        return c.rowcount > 0
    except Exception as e:
        print(f'[cancelar_reserva_ticket] {e!r}', file=sys.stderr)
        return False
    finally:
        release(conn)


# ── Welcome ────────────────────────────────────────────────────────────────────
def get_welcome_config():
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT id, title, message, channel_id FROM welcome_config WHERE id=1')
        row = c.fetchone()
        return {'id': row[0], 'title': row[1], 'message': row[2], 'channel_id': row[3]} if row else None
    except Exception as e:
        print(f'[get_welcome_config] {e!r}', file=sys.stderr)
        return None
    finally:
        release(conn)

def set_welcome_config(title, message, channel_id=''):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('INSERT INTO welcome_config (id,title,message,channel_id) VALUES (1,%s,%s,%s) ON CONFLICT (id) DO UPDATE SET title=%s, message=%s, channel_id=%s', (title, message, channel_id, title, message, channel_id))
        conn.commit()
    finally:
        release(conn)

# ── Scheduled Events ───────────────────────────────────────────────────────────
# Ordem tem que bater com a das colunas na tabela (as queries usam SELECT *).
# link_url foi adicionado via ALTER TABLE, então vem por último.
SCHED_KEYS = ['id','title','description','channel_id','thread_id','message_id',
              'slots','scheduled_time','status','notify_30','notify_15',
              'ping_type','ping_role_id','created_by','created_at','link_url']

def get_scheduled_event(event_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT * FROM scheduled_events WHERE id=%s', (event_id,))
        return _row_to_dict(c.fetchone(), SCHED_KEYS)
    finally:
        release(conn)

def get_evento_imagem_id(event_id):
    """Id da imagem da composição do evento, ou None (23/12/2026).

    O site grava em evento_imagem quando o evento nasce de um template com
    imagem. A tabela é criada pelo site: antes dele publicar ela não existe, e
    aí o evento simplesmente sai sem imagem."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT imagem_id FROM evento_imagem WHERE event_id=%s', (event_id,))
        r = c.fetchone()
        return r[0] if r else None
    except Exception as e:
        print(f'[get_evento_imagem_id] {e!r}', file=sys.stderr)
        desfazer(conn)
        return None
    finally:
        release(conn)

def get_active_scheduled_events():
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM scheduled_events WHERE status NOT IN ('finished','cancelled','split_done','pending_delete','deleting') ORDER BY scheduled_time")
        return [_row_to_dict(r, SCHED_KEYS) for r in c.fetchall()]
    finally:
        release(conn)

def guardar_post_do_evento(event_id, message_id, thread_id=''):
    """Guarda o que já saiu no Discord e devolve o estado do evento (None: não existe mais).

    Com o tópico criado o evento está no ar e passa de 'posting' a 'waiting'. Quem
    cancelou ou apagou no site enquanto o bot postava não é atropelado: só troca se o
    estado ainda for 'posting' (V3-04 e V3-05)."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE scheduled_events SET message_id=%s, thread_id=%s WHERE id=%s RETURNING status",
                  (message_id, thread_id, event_id))
        r = c.fetchone()
        estado = r[0] if r else None
        if thread_id and estado == 'posting':
            estado = 'waiting'
            c.execute("UPDATE scheduled_events SET status=%s WHERE id=%s", (estado, event_id))
        conn.commit()
        return estado
    finally:
        release(conn)

def update_scheduled_event_notify(event_id, notify_30=None, notify_15=None):
    conn = get_connection()
    try:
        c = conn.cursor()
        if notify_30 is not None:
            c.execute('UPDATE scheduled_events SET notify_30=%s WHERE id=%s', (notify_30, event_id))
        if notify_15 is not None:
            c.execute('UPDATE scheduled_events SET notify_15=%s WHERE id=%s', (notify_15, event_id))
        conn.commit()
    finally:
        release(conn)

_AVISOS = {30: 'notify_30', 15: 'notify_15'}

def reivindicar_aviso(event_id, minutos):
    """Marca o aviso de 30/15 min como enviado ANTES de mandar as DMs. True só
    pra quem marcou.

    Marcava DEPOIS das DMs (uma por inscrito, ~250ms cada): um restart no meio
    mandava tudo de novo, e dois processos no deploy mandavam em dobro (revisão
    de 29/10, B-18)."""
    coluna = _AVISOS[minutos]
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('UPDATE scheduled_events SET ' + coluna + '=1 '
                  'WHERE id=%s AND COALESCE(' + coluna + ', 0)=0', (event_id,))
        conn.commit()
        return c.rowcount > 0
    finally:
        release(conn)

# ── Pending Splits (splits criados pelo site, aprovados via Discord) ──────────
def get_pending_splits_unposted():
    """Splits que o site criou mas que o bot ainda não postou no financeiro
    (discord_message_id vazio) — o poller do site_splits.py roda isso a cada
    ciclo e posta o embed com Aprovar/Recusar pra cada um encontrado aqui."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('''SELECT ps.id, ps.event_id, ps.total_loot, ps.repair_cost,
                            ps.guild_tax_pct, ps.vendor_tax_pct, ps.per_player,
                            ps.num_players, ps.participants_json, ps.submitted_by, se.title
                     FROM pending_splits ps
                     LEFT JOIN scheduled_events se ON se.id = ps.event_id
                     WHERE ps.status='pending' AND (ps.discord_message_id IS NULL OR ps.discord_message_id='')
                     ORDER BY ps.submitted_at''')
        return [{'id': r[0], 'event_id': r[1], 'total_loot': r[2], 'repair_cost': r[3],
                 'guild_tax_pct': r[4], 'vendor_tax_pct': r[5], 'per_player': r[6],
                 'num_players': r[7], 'participants_json': r[8], 'submitted_by': r[9],
                 'event_title': r[10] or f'Evento #{r[1]}'} for r in c.fetchall()]
    except Exception as e:
        print(f'[pending_splits] erro ao listar não postados: {e}', file=sys.stderr)
        return []
    finally:
        release(conn)

def get_posted_pending_splits():
    """Splits já postados no Discord e ainda pendentes — usado no on_ready pra
    recriar as Views (botões) depois de um restart do bot, senão os botões de
    mensagens antigas param de responder."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT id FROM pending_splits WHERE status='pending' AND discord_message_id IS NOT NULL AND discord_message_id != ''")
        return [{'id': r[0]} for r in c.fetchall()]
    except Exception as e:
        print(f'[pending_splits] erro ao listar postados: {e}', file=sys.stderr)
        return []
    finally:
        release(conn)

def mark_pending_split_posted(split_id, message_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('UPDATE pending_splits SET discord_message_id=%s WHERE id=%s', (message_id, split_id))
        conn.commit()
    finally:
        release(conn)

# Hora de Brasilia a partir do que o banco guarda — que e' UTC nos dois tipos
# de coluna desta base:
# - TEXT do DEFAULT CURRENT_TIMESTAMP ('2026-09-27 22:46:19.67+00'): precisa
#   de ::timestamptz. O ::timestamp joga fora o "+00" e o AT TIME ZONE passa a
#   ler a hora UTC como se fosse de Brasilia, adiantando 6h.
# - TIMESTAMP sem fuso do DEFAULT NOW() (banco em UTC): precisa dizer que e'
#   UTC antes de converter, pelo mesmo motivo.
# Ate' 27/09 os dois estavam errados no /extrato_do_dia: das 18h a meia-noite
# (o horario dos eventos) tudo caia no dia seguinte, e a hora saia 6h adiantada.
def _hora_brt_texto(col):
    return (f"(CASE WHEN {col} ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}' "
            f"THEN {col}::timestamptz END) AT TIME ZONE 'America/Sao_Paulo'")


def _hora_brt_utc(col):
    return f"({col} AT TIME ZONE 'UTC' AT TIME ZONE 'America/Sao_Paulo')"


def get_extrato_do_dia(dias_atras=0):
    """Splits e movimentacao de prata de um dia, no horario de Brasilia.

    Nasceu de "quero o extrato dos eventos depositados hoje" — que ate' entao
    exigia consultar o banco na mao. Ver _hora_brt_texto sobre o fuso.

    O dia do evento é o da aprovação (ou da recusa), que é quando a prata cai na
    conta; o que ainda espera fica no dia do envio. Usava sempre o envio: enviado de
    noite e aprovado de manhã, o evento saía num dia e o pagamento no outro. Os
    eventos do próprio bot (/depositar_evento) entram juntos, porque o loot deles está
    na mesma movimentação (BUG-D9, revisão de 12/2026).

    Devolve (splits, movimentacao). 'quando' de cada split ja' vem em Brasilia.
    """
    conn = get_connection()
    try:
        c = conn.cursor()
        alvo = f"(NOW() AT TIME ZONE 'America/Sao_Paulo')::date - {int(dias_atras)}"
        quando = _hora_brt_utc('COALESCE(p.reviewed_at, p.submitted_at)')
        # approved_at é texto SEM fuso, em UTC (o approve_event grava datetime.now()).
        quando_bot = _hora_brt_utc("(CASE WHEN ev.approved_at ~ '^[0-9]{4}-' THEN ev.approved_at::timestamp END)")
        c.execute(f"""
            SELECT p.id, e.title, p.total_loot, p.repair_cost, p.guild_tax_pct,
                   p.vendor_tax_pct, p.per_player, p.num_players, p.submitted_by,
                   p.reviewed_by, p.status, {quando} AS quando
            FROM pending_splits p
            LEFT JOIN scheduled_events e ON e.id = p.event_id
            WHERE ({quando})::date = {alvo}
            UNION ALL
            SELECT ev.id, ev.title, ev.total_value, ev.repair_value, NULL, NULL,
                   TRUNC(ev.net_value / NULLIF(n.gente, 0)), n.gente, ev.creator_name,
                   ev.approved_by, ev.status, {quando_bot}
            FROM events ev
            CROSS JOIN LATERAL (SELECT COUNT(*) AS gente FROM event_participants x
                                WHERE x.event_id = ev.id) n
            WHERE ev.status = 'approved' AND ({quando_bot})::date = {alvo}
            ORDER BY quando""")
        splits = [{'id': r[0], 'titulo': r[1] or f'evento {r[0]}', 'loot': r[2],
                   'reparo': r[3] or 0, 'taxa_guild': r[4], 'taxa_vendedor': r[5],
                   'por_player': r[6], 'players': r[7], 'enviou': r[8],
                   'aprovou': r[9], 'status': r[10], 'quando': r[11]}
                  for r in c.fetchall()]

        c.execute(f"""
            SELECT type, COUNT(*), COUNT(DISTINCT discord_id), SUM(amount)
            FROM transactions
            WHERE ({_hora_brt_texto('created_at')})::date = {alvo}
            GROUP BY type ORDER BY SUM(amount) DESC""")
        mov = [{'tipo': r[0], 'lancamentos': r[1], 'pessoas': r[2], 'total': r[3]}
               for r in c.fetchall()]
        return splits, mov
    finally:
        release(conn)


def get_pending_split(split_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('''SELECT ps.id, ps.event_id, ps.total_loot, ps.repair_cost, ps.guild_tax_pct, ps.vendor_tax_pct,
                            ps.per_player, ps.num_players, ps.participants_json, ps.submitted_by, ps.status, se.title
                     FROM pending_splits ps LEFT JOIN scheduled_events se ON se.id = ps.event_id
                     WHERE ps.id=%s''', (split_id,))
        r = c.fetchone()
        if not r: return None
        return {'id': r[0], 'event_id': r[1], 'total_loot': r[2], 'repair_cost': r[3],
                'guild_tax_pct': r[4], 'vendor_tax_pct': r[5], 'per_player': r[6],
                'num_players': r[7], 'participants_json': r[8], 'submitted_by': r[9], 'status': r[10],
                'event_title': r[11] or f'Evento #{r[1]}'}
    finally:
        release(conn)

def approve_pending_split(split_id, reviewed_by):
    """UPDATE condicional (WHERE status='pending') — atômico, evita dois cliques
    quase simultâneos (Discord + site, ou dois admins no Discord) aprovando e
    depositando a prata em dobro."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE pending_splits SET status='approved', reviewed_by=%s, reviewed_at=NOW() WHERE id=%s AND status='pending'",
                  (reviewed_by, split_id))
        conn.commit()
        return c.rowcount > 0
    finally:
        release(conn)

def reject_pending_split(split_id, reviewed_by, motivo=''):
    """Recusa o split, com o motivo, e devolve o evento para Finalizados. O bot avisa quem
    enviou (avisar_recusa; ver site_splits._avisar_recusas), venha a recusa de onde vier."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE pending_splits SET status='rejected', reviewed_by=%s, reviewed_at=NOW(), "
                  "motivo_recusa=%s, avisar_recusa=TRUE WHERE id=%s AND status='pending'",
                  (reviewed_by, motivo, split_id))
        # O resultado é o da RECUSA. Antes lia o rowcount do UPDATE do evento,
        # que casa sempre: recusar um split que outro líder acabou de aprovar
        # devolvia True e voltava o evento split_done para 'finished' — ele
        # podia ser dividido de novo e pago em dobro (revisão de 29/10, B-08).
        # Mesma correção no db.py do site.
        venceu = c.rowcount > 0
        if venceu:
            c.execute("UPDATE scheduled_events SET status='finished' "
                      "WHERE id=(SELECT event_id FROM pending_splits WHERE id=%s) AND status='pending_split'",
                      (split_id,))
        conn.commit()
        return venceu
    finally:
        release(conn)

def splits_recusados_sem_aviso():
    """Recusados que quem enviou ainda não sabe. Os de antes de 28/12/2026 não entram."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('''SELECT ps.id, ps.event_id, ps.submitted_by, ps.enviado_por_id, ps.reviewed_by, ps.motivo_recusa, se.title
                     FROM pending_splits ps LEFT JOIN scheduled_events se ON se.id = ps.event_id
                     WHERE ps.avisar_recusa ORDER BY ps.id''')
        return [{'id': r[0], 'event_id': r[1], 'submitted_by': r[2], 'enviado_por_id': r[3] or '', 'reviewed_by': r[4],
                 'motivo': r[5], 'event_title': r[6] or f'Evento #{r[1]}'} for r in c.fetchall()]
    finally:
        release(conn)

def marcar_recusa_avisada(split_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('UPDATE pending_splits SET avisar_recusa=FALSE WHERE id=%s', (split_id,))
        conn.commit()
    finally:
        release(conn)

def save_split_participants(event_id, participants, event_title=''):
    """Credita o saldo de cada participante — só chamado depois que o split foi
    aprovado (botão Aprovar no Discord). participants: [{'name','discord_id',
    'amount','pct'}]. Espelha o save_split do site (mesma tabela event_participants
    compartilhada), incluindo o registro em `transactions` pro /extrato mostrar.

    TUDO NUMA TRANSAÇÃO SÓ — ou todo mundo recebe, ou ninguém recebe.

    Antes havia um commit POR PARTICIPANTE e um except que só imprimia no log e
    seguia em frente. Se o banco falhasse no meio do lote, metade recebia e
    metade não; e como o split já tinha sido marcado 'approved' pela
    reivindicação atômica, ninguém conseguia reaprovar (o WHERE status='pending'
    não achava mais linha). A prata dos que faltaram simplesmente sumia, com um
    print no log como único rastro. Refazer na mão também não resolvia: o
    crédito é `balance + EXCLUDED.balance`, aditivo, então quem já tinha
    recebido recebia de novo.

    Agora a exceção PROPAGA: quem chama devolve o split pra 'pending' (ver
    revert_pending_split) e o botão volta a funcionar, sem nada creditado.
    """
    desc = f'Evento: {event_title}' if event_title else f'Evento #{event_id}'
    conn = get_connection()
    try:
        c = conn.cursor()
        for p in participants:
            amount = int(p.get('amount', 0))
            c.execute('''INSERT INTO event_participants (event_id, discord_id, username, share)
                         VALUES (%s, %s, %s, %s)
                         ON CONFLICT (event_id, discord_id) DO UPDATE SET share=EXCLUDED.share, username=EXCLUDED.username''',
                      (event_id, p.get('discord_id', ''), p['name'], amount))
            if amount > 0 and p.get('discord_id'):
                c.execute('''INSERT INTO players (discord_id, username, balance, total_earned)
                             VALUES (%s, %s, %s, %s)
                             ON CONFLICT (discord_id) DO UPDATE SET
                             balance = players.balance + EXCLUDED.balance,
                             total_earned = players.total_earned + EXCLUDED.total_earned,
                             username = EXCLUDED.username''',
                          (p['discord_id'], p['name'], amount, amount))
                c.execute('''INSERT INTO transactions (discord_id, amount, type, description, created_by)
                             VALUES (%s, %s, 'loot', %s, %s)''',
                          (p['discord_id'], amount, desc, 'Split (site)'))

        # Marcar o evento entra na MESMA transação: sem isso dava pra creditar
        # todo mundo e mesmo assim o evento continuar aparecendo como pendente.
        c.execute("UPDATE scheduled_events SET status='split_done' WHERE id=%s", (event_id,))
        conn.commit()
    except Exception:
        desfazer(conn)
        raise
    finally:
        release(conn)


def credit_event_participants(event_id, event_title, creditos, created_by):
    """Credita o lote do /depositar_evento numa TRANSAÇÃO SÓ.

    creditos: [(discord_id, username, valor)] com valor > 0.

    Antes o cog fazia update_player_balance + add_transaction por participante,
    cada um com commit próprio e um except que só logava e seguia (`continue`).
    Dois problemas: falha no meio pagava metade e o evento já estava 'approved'
    pela reivindicação atômica, então não dava pra completar; e como eram DUAS
    chamadas separadas, dava pra creditar a prata e falhar só o registro em
    `transactions`, deixando o dinheiro sem rastro nenhum no extrato.

    Propaga a exceção — quem chama devolve o evento pra 'pending'."""
    desc = f'Evento #{event_id:04d}: {event_title}'
    conn = get_connection()
    try:
        c = conn.cursor()
        for discord_id, username, valor in creditos:
            c.execute('''INSERT INTO players (discord_id, username, balance, total_earned)
                         VALUES (%s, %s, %s, %s)
                         ON CONFLICT (discord_id) DO UPDATE SET
                         balance = players.balance + EXCLUDED.balance,
                         total_earned = players.total_earned + EXCLUDED.total_earned,
                         username = EXCLUDED.username''',
                      (discord_id, username, valor, valor))
            c.execute('''INSERT INTO transactions (discord_id, amount, type, description, created_by)
                         VALUES (%s, %s, 'loot', %s, %s)''',
                      (discord_id, valor, desc, created_by))
        conn.commit()
    except Exception:
        desfazer(conn)
        raise
    finally:
        release(conn)


def revert_event_approval(event_id):
    """Devolve um evento de 'approved' pra 'pending' quando o crédito falhou."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE events SET status='pending', approved_by='', approved_at='' "
                  "WHERE id=%s AND status='approved'", (event_id,))
        ok = c.rowcount > 0
        conn.commit()
        return ok
    except Exception as e:
        print(f'[revert_event_approval] {e!r}', file=sys.stderr)
        return False
    finally:
        release(conn)


def revert_pending_split(split_id):
    """Devolve um split de 'approved' pra 'pending' quando o crédito falhou.

    Sem isso o split ficava preso em 'approved' com ninguém creditado e sem
    nenhuma tela pra tentar de novo."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE pending_splits SET status='pending', reviewed_by='', reviewed_at=NULL "
                  "WHERE id=%s AND status='approved'", (split_id,))
        ok = c.rowcount > 0
        conn.commit()
        return ok
    except Exception as e:
        print(f'[revert_pending_split] {e!r}', file=sys.stderr)
        return False
    finally:
        release(conn)


# ── Auto-purge: confirmação em múltiplas verificações ──────────────────────────
STRIKE_JANELA_HORAS = 5   # o ciclo do purge é de 6h
STRIKE_VALE_DIAS = 7      # falta mais velha que isto não é "seguida": a conta recomeça


def purge_strike_add(discord_id, albion_nick):
    """Registra que este membro apareceu como fora da guild AGORA e devolve quantas
    verificações consecutivas isso já aconteceu.

    Só conta uma por janela de STRIKE_JANELA: o ciclo do purge roda a cada 6h,
    mas também logo que o bot sobe — dois deploys com minutos de diferença
    davam 2 strikes e rebaixavam quem a API deixou de fora uma vez (B-22).
    E falta antiga não conta: quem caiu em outubro e voltou em dezembro perdia o
    cargo na primeira falta (V3-14)."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('''INSERT INTO purge_strikes (discord_id, albion_nick, strikes, updated_at)
                     VALUES (%s, %s, 1, NOW())
                     ON CONFLICT (discord_id) DO UPDATE SET
                       strikes = CASE WHEN purge_strikes.updated_at < NOW() - make_interval(days => %s) THEN 1
                                      WHEN purge_strikes.updated_at < NOW() - make_interval(hours => %s)
                                      THEN purge_strikes.strikes + 1 ELSE purge_strikes.strikes END,
                       albion_nick = EXCLUDED.albion_nick,
                       updated_at = CASE WHEN purge_strikes.updated_at < NOW() - make_interval(hours => %s)
                                         THEN NOW() ELSE purge_strikes.updated_at END
                     RETURNING strikes''',
                  (discord_id, albion_nick, STRIKE_VALE_DIAS, STRIKE_JANELA_HORAS, STRIKE_JANELA_HORAS))
        row = c.fetchone()
        conn.commit()
        return int(row[0]) if row else 1
    except Exception as e:
        print(f'[purge_strikes] erro ao registrar: {e}', file=sys.stderr)
        return 1
    finally:
        release(conn)

def purge_strike_clear(discord_id):
    """Apareceu na guild — zera o histórico pra que uma ausência futura comece de novo."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('DELETE FROM purge_strikes WHERE discord_id=%s', (discord_id,))
        conn.commit()
    except Exception as e:
        print(f'[purge_strikes] erro ao limpar: {e}', file=sys.stderr)
    finally:
        release(conn)


# ── Fila de registro (API do Albion fora) ───────────────────────────────────────
def registro_fila_add(discord_id, guild_id, nick, origem, pedido_por, channel_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('''INSERT INTO registro_fila
                     (discord_id, guild_id, nick, origem, pedido_por, channel_id)
                     VALUES (%s, %s, %s, %s, %s, %s)
                     ON CONFLICT (discord_id) DO UPDATE SET
                     guild_id=EXCLUDED.guild_id, nick=EXCLUDED.nick, origem=EXCLUDED.origem,
                     pedido_por=EXCLUDED.pedido_por, channel_id=EXCLUDED.channel_id''',
                  (discord_id, guild_id, nick, origem, pedido_por, channel_id))
        conn.commit()
    finally:
        release(conn)

def registro_fila_listar():
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('''SELECT discord_id, guild_id, nick, origem, pedido_por, channel_id
                     FROM registro_fila ORDER BY created_at LIMIT 50''')
        colunas = ('discord_id', 'guild_id', 'nick', 'origem', 'pedido_por', 'channel_id')
        return [dict(zip(colunas, linha)) for linha in c.fetchall()]
    finally:
        release(conn)

def registro_fila_tirar(discord_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('DELETE FROM registro_fila WHERE discord_id=%s', (discord_id,))
        conn.commit()
    finally:
        release(conn)


# ── Vínculo Discord -> personagem (SEG-12, revisão de dezembro) ─────────────────
# Quem é quem vinha do apelido, que muda e se repete. Fica no guild_config, uma
# chave por pessoa: assim já vai na cópia diária e volta na restauração.
VINCULO = 'personagem:'


def vincular_personagem(discord_id, personagem):
    """Registro feito: esta conta do Discord é este personagem. O último registro
    vale: a conta antiga que tinha o mesmo personagem perde o vínculo."""
    conn = get_connection()
    try:
        c = conn.cursor()
        chave = VINCULO + str(discord_id)
        c.execute('DELETE FROM guild_config WHERE key LIKE %s AND key <> %s AND LOWER(value) = LOWER(%s)',
                  (VINCULO + '%', chave, personagem))
        c.execute('''INSERT INTO guild_config (key, value) VALUES (%s, %s)
                     ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value''', (chave, personagem))
        conn.commit()
    finally:
        release(conn)


def vincular_quem_falta(pares):
    """[(discord_id, personagem)] de quem se registrou antes de o vínculo existir.
    Só preenche o que falta: não troca vínculo nem dá a alguém o personagem que já
    é de outra conta. Devolve quantos gravou."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT key FROM guild_config WHERE key LIKE %s', (VINCULO + '%',))
        ja = {r[0] for r in c.fetchall()}
        novos = 0
        for discord_id, personagem in pares:
            if VINCULO + str(discord_id) in ja:
                continue
            c.execute('''INSERT INTO guild_config (key, value)
                         SELECT CAST(%s AS TEXT), CAST(%s AS TEXT) WHERE NOT EXISTS (
                           SELECT 1 FROM guild_config WHERE key LIKE %s AND LOWER(value) = LOWER(%s))
                         ON CONFLICT (key) DO NOTHING''',
                      (VINCULO + str(discord_id), personagem, VINCULO + '%', personagem))
            novos += c.rowcount
        conn.commit()
        return novos
    finally:
        release(conn)


def personagens_vinculados():
    """{discord_id: personagem}. Erro de banco propaga: sem saber quem é quem, é
    melhor parar do que agir na pessoa errada."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT key, value FROM guild_config WHERE key LIKE %s', (VINCULO + '%',))
        return {chave[len(VINCULO):]: valor for chave, valor in c.fetchall()}
    finally:
        release(conn)


# ── Confisco de saldo (membro saiu do servidor) ─────────────────────────────────
def create_member_departure(discord_id, username, balance):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('''INSERT INTO member_departures (discord_id, username, balance)
                     VALUES (%s, %s, %s) RETURNING id''', (discord_id, username, balance))
        new_id = c.fetchone()[0]
        conn.commit()
        return new_id
    finally:
        release(conn)

def set_member_departure_message(departure_id, channel_id, message_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('UPDATE member_departures SET channel_id=%s, message_id=%s WHERE id=%s',
                  (channel_id, message_id, departure_id))
        conn.commit()
    finally:
        release(conn)

def get_member_departure(departure_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT id, discord_id, username, balance, status FROM member_departures WHERE id=%s',
                  (departure_id,))
        r = c.fetchone()
        if not r: return None
        return {'id': r[0], 'discord_id': r[1], 'username': r[2], 'balance': r[3], 'status': r[4]}
    finally:
        release(conn)

def get_pending_member_departures():
    """Avisos de saída ainda pendentes (nem confiscados nem cancelados) — usado
    no on_ready pra recriar as Views (botões) depois de um restart do bot."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT id FROM member_departures WHERE status='pending' AND message_id != ''")
        return [{'id': r[0]} for r in c.fetchall()]
    except Exception as e:
        print(f'[member_departures] erro ao listar pendentes: {e}', file=sys.stderr)
        return []
    finally:
        release(conn)

def confiscar_saida(departure_id, por):
    """Confisca o saldo de quem saiu, tudo numa transação. Devolve quanto saiu,
    ou None se o aviso já tinha sido processado.

    Eram dois passos com commit cada (marcar 'confiscated', depois zerar): se o
    segundo falhasse, o aviso ficava "Já processado" e a prata não saía. E
    zerava o saldo de AGORA: quem saiu, voltou e ganhou prata noutro evento
    perdia tudo num clique no aviso antigo. Agora tira no máximo o saldo do
    aviso (revisão de 29/10, B-09)."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE member_departures SET status='confiscated' WHERE id=%s AND status='pending' "
                  "RETURNING discord_id, balance", (departure_id,))
        row = c.fetchone()
        if not row:
            conn.rollback()
            return None
        discord_id, do_aviso = row[0], float(row[1] or 0)
        _travar_saldo(c, discord_id)
        c.execute('UPDATE players p SET balance = p.balance - LEAST(GREATEST(p.balance, 0), %s) '
                  'FROM players old WHERE p.discord_id=%s AND old.discord_id=p.discord_id '
                  'RETURNING old.balance - p.balance', (do_aviso, discord_id))
        tirado = c.fetchone()
        valor = float(tirado[0]) if tirado else 0.0
        if valor > 0:
            _inserir_extrato(c, discord_id, -valor,
                             ('confiscation', 'Saldo confiscado — membro saiu do servidor', por))
        conn.commit()
        return valor
    except Exception:
        conn.rollback()
        raise
    finally:
        release(conn)


def resolve_member_departure(departure_id, status):
    """UPDATE condicional (WHERE status='pending') — atômico, evita dois cliques
    quase simultâneos (dois admins) confiscando ou confiscar+cancelar em dobro."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE member_departures SET status=%s WHERE id=%s AND status='pending'",
                  (status, departure_id))
        conn.commit()
        return c.rowcount > 0
    finally:
        release(conn)


def get_scheduled_event_by_thread(thread_id):
    """PROPAGA a exceção de propósito (não retorna None em erro).

    Antes um `except Exception: return None` engolia falha de banco, e quem
    chamava não tinha como distinguir "deu erro" de "não existe evento nessa
    thread" — o bot tratava as duas como a segunda e ficava mudo. Numa rajada de
    inscrições, era exatamente esse o sintoma. Quem chama trata o erro."""
    conn = get_connection()
    try:
        c = conn.cursor()
        # pending_delete/deleting entram aqui junto com os encerrados: o evento
        # esta a caminho de ser apagado, entao ninguem mais pode se inscrever
        # nem receber DM de lembrete dele nesse intervalo.
        c.execute("SELECT * FROM scheduled_events WHERE thread_id=%s AND status NOT IN ('finished','cancelled','split_done','pending_delete','deleting')", (thread_id,))
        return _row_to_dict(c.fetchone(), SCHED_KEYS)
    finally:
        release(conn)

def get_scheduled_event_by_thread_any_status(thread_id):
    """Igual ao de cima, mas SEM filtrar por status.

    Serve pra distinguir dois casos que antes eram tratados igual (silêncio):
    thread de um evento já encerrado x thread que não é de evento nenhum. No
    primeiro, a pessoa digitou o número do slot e merece saber por que nada
    aconteceu; no segundo, o bot não deve dizer nada.

    Também propaga a exceção, pelo mesmo motivo do de cima."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM scheduled_events WHERE thread_id=%s", (thread_id,))
        return _row_to_dict(c.fetchone(), SCHED_KEYS)
    finally:
        release(conn)


# ── Slot Assignments ───────────────────────────────────────────────────────────
SLOT_KEYS = ['id','scheduled_event_id','slot_number','discord_id','username','assigned_at']

def get_slot_assignments(event_id):
    """PROPAGA a exceção, como as outras leituras de evento (get_event,
    get_active_events, get_event_participants, get_scheduled_event...). Antes
    devolviam [] ou None em erro, e o painel era redesenhado com todos os slots
    "Vazio" (revisão de 29/10, B-16). Quem chama trata."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT * FROM slot_assignments WHERE scheduled_event_id=%s ORDER BY slot_number', (event_id,))
        return [_row_to_dict(r, SLOT_KEYS) for r in c.fetchall()]
    finally:
        release(conn)

def assign_slot(event_id, slot_number, discord_id, username):
    """Sempre devolve texto: 'ok', 'has_slot', 'already_taken', 'sem_slot' ou 'erro'.

    Nunca levanta. Quem chama (on_message no scheduled_events) não trata
    exceção — se uma escapasse daqui, o jogador digitaria o número do slot e não
    receberia resposta nenhuma, nem sequer um aviso de falha.
    """
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT slot_number FROM slot_assignments WHERE scheduled_event_id=%s AND discord_id=%s', (event_id, discord_id))
        if c.fetchone():
            return 'has_slot'
        # O número é conferido aqui, e não só na lista que o bot leu antes: o site pode ter
        # tirado a vaga nesse meio-tempo (C-02).
        c.execute('INSERT INTO slot_assignments (scheduled_event_id,slot_number,discord_id,username) '
                  'SELECT id,%s,%s,%s FROM scheduled_events WHERE id=%s AND json_array_length(slots::json) >= %s',
                  (slot_number, discord_id, username, event_id, slot_number))
        if not c.rowcount:
            return 'sem_slot'
        conn.commit()
        return 'ok'
    except Exception as e:
        desfazer(conn)
        # Colisão no índice único = alguém pegou o slot primeiro, e isso é
        # tráfego normal. Só ESSE caso é "ocupado"; qualquer outro erro tem que
        # aparecer, senão uma queda do banco vira "slot já está ocupado" pro
        # jogador, que fica tentando outro número achando que o problema é ele.
        if violacao_de_unicidade(e):
            print(f'[assign_slot] slot {slot_number} do evento {event_id} ja ocupado')
            return 'already_taken'
        print(f'[assign_slot] evento={event_id} slot={slot_number} {e!r}', file=sys.stderr)
        return 'erro'
    finally:
        release(conn)

def unassign_slot(event_id, slot_number, discord_id):
    """True (saiu), False (nao estava nesse slot) ou None (falha de banco).

    O None importa: antes a excecao subia daqui e quem chama nao tratava, entao
    a pessoa digitava -13 e nao recebia NADA — nem reacao, nem mensagem — sem
    saber se tinha saido. Ficar mudo e' o que faz alguem abrir chamado dizendo
    'o bot nao esta tirando'.
    """
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('DELETE FROM slot_assignments WHERE scheduled_event_id=%s AND slot_number=%s AND discord_id=%s',
                  (event_id, slot_number, discord_id))
        changed = c.rowcount > 0
        conn.commit()
        return changed
    except Exception as e:
        desfazer(conn)
        print(f'[unassign_slot] evento={event_id} slot={slot_number} {e!r}', file=sys.stderr)
        return None
    finally:
        release(conn)


def get_slot_owner(event_id, slot_number):
    """Quem esta no slot, ou None. Usado so pra mensagem de ajuda."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT discord_id FROM slot_assignments '
                  'WHERE scheduled_event_id=%s AND slot_number=%s', (event_id, slot_number))
        row = c.fetchone()
        return row[0] if row else None
    finally:
        release(conn)

def get_player_slot(event_id, discord_id):
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT slot_number FROM slot_assignments WHERE scheduled_event_id=%s AND discord_id=%s', (event_id, discord_id))
        row = c.fetchone()
        return row[0] if row else None
    finally:
        release(conn)

def get_pending_post_events():
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM scheduled_events WHERE status='pending_post' ORDER BY id")
        return [_row_to_dict(r, SCHED_KEYS) for r in c.fetchall()]
    except Exception as e:
        print(f'[get_pending_post_events] {e!r}', file=sys.stderr)
        return []
    finally:
        release(conn)

def requeue_stuck_events():
    """Devolve pra fila eventos presos em estado intermediario. Chamado no boot.

    'posting' e 'reopening' sao marcados ANTES da chamada ao Discord justamente
    pra nao processar duas vezes. O efeito colateral e que, se o processo morre
    nesse intervalo, o evento nao volta sozinho: post_pending_task procura
    'pending_post' e reopen_pending_task procura 'pending_reopen'.

    Rodar so no boot e' o que torna isso seguro — nenhum ciclo esta no meio do
    trabalho nesse momento, entao nao ha risco de roubar um evento que outra
    execucao esteja processando agora.

    O 'posting' precisa de cuidado extra por causa da ordem em _post_event:
    manda a mensagem -> guarda o message_id -> cria o topico -> guarda o thread_id.

    - Com thread_id preenchido, o post JA deu certo: vai direto pra 'waiting'.
      Repostar aqui criaria um evento duplicado no canal.
    - Sem thread_id, volta pra fila. Se a mensagem chegou a sair, o message_id esta
      no banco e o _post_event apaga essa sobra antes de postar de novo."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE scheduled_events SET status='waiting' "
                  "WHERE status='posting' AND COALESCE(thread_id,'') <> ''")
        n = c.rowcount
        c.execute("UPDATE scheduled_events SET status='pending_post' "
                  "WHERE status='posting' AND COALESCE(thread_id,'') = ''")
        n += c.rowcount
        # A releitura do topico e' idempotente (assign_slot devolve 'has_slot' /
        # 'already_taken'), entao devolver pra fila nao duplica inscricao.
        c.execute("UPDATE scheduled_events SET status='pending_reopen' WHERE status='reopening'")
        n += c.rowcount
        # Apagar também é idempotente: tópico que já sumiu devolve NotFound e é
        # tratado como sucesso. Sem esta linha, um restart no meio da exclusão
        # deixava o evento preso em 'deleting' pra sempre — fora da fila do bot
        # (que procura 'pending_delete') e sem nenhum jeito de destravar.
        c.execute("UPDATE scheduled_events SET status='pending_delete' WHERE status='deleting'")
        n += c.rowcount
        conn.commit()
        return n
    except Exception as e:
        print(f'[requeue_stuck_events] {e!r}', file=sys.stderr)
        return 0
    finally:
        release(conn)

def get_pending_delete_events():
    """Eventos que o site mandou APAGAR (nao so cancelar).

    Mesmo padrao do pending_post/pending_reopen: o site so marca o status, quem
    fala com o Discord e' o bot. Antes o evento sumia do site e o topico
    continuava no Discord — a galera seguia se inscrevendo num evento que nao
    existia mais."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM scheduled_events WHERE status='pending_delete' ORDER BY id")
        return [_row_to_dict(r, SCHED_KEYS) for r in c.fetchall()]
    except Exception as e:
        print(f'[get_pending_delete_events] {e!r}', file=sys.stderr)
        return []
    finally:
        release(conn)


def delete_scheduled_event(event_id):
    """Apaga o evento e as inscricoes dele, numa transacao so.

    Se sobrasse slot_assignments apontando pra um evento que nao existe mais, a
    conferencia e o proximo evento com o mesmo id herdariam gente fantasma."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('DELETE FROM slot_assignments WHERE scheduled_event_id=%s', (event_id,))
        c.execute('DELETE FROM evento_edicoes WHERE event_id=%s', (event_id,))
        c.execute('DELETE FROM scheduled_events WHERE id=%s', (event_id,))
        conn.commit()
        print(f'[delete_scheduled_event] evento {event_id} apagado')
        return True
    except Exception as e:
        desfazer(conn)
        print(f'[delete_scheduled_event] {event_id}: {e!r}', file=sys.stderr)
        return False
    finally:
        release(conn)


def get_edicoes_pendentes():
    """O que o site mudou em evento que já está no Discord, na ordem em que mudou (C-02)."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT e.id, e.event_id, e.aviso, e.avisar, e.imagem FROM evento_edicoes e '
                  'JOIN scheduled_events s ON s.id = e.event_id '
                  "WHERE NOT e.feita AND s.status IN ('waiting','active') ORDER BY e.id")
        return [_row_to_dict(r, ['id', 'event_id', 'aviso', 'avisar', 'imagem']) for r in c.fetchall()]
    finally:
        release(conn)


def marcar_edicao(edicao_id, feita):
    """True se mudou. Com dois bots no ar durante um deploy, só um escreve o aviso."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('UPDATE evento_edicoes SET feita=%s WHERE id=%s AND feita IS DISTINCT FROM %s', (feita, edicao_id, feita))
        mudou = c.rowcount > 0
        conn.commit()
        return mudou
    finally:
        release(conn)


def ultima_renumeracao(event_id):
    """Quando os números das vagas mudaram pela última vez, ou None."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT MAX(criada_em) FROM evento_edicoes WHERE event_id=%s AND renumerou', (event_id,))
        return c.fetchone()[0]
    finally:
        release(conn)


def get_pending_reopen_events():
    """Eventos que o site mandou reabrir (botao Reabrir na aba Finalizados).

    Mesmo padrao do pending_post: o site so marca o status, quem fala com o
    Discord e o bot."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM scheduled_events WHERE status='pending_reopen' ORDER BY id")
        return [_row_to_dict(r, SCHED_KEYS) for r in c.fetchall()]
    except Exception as e:
        print(f'[get_pending_reopen_events] {e!r}', file=sys.stderr)
        return []
    finally:
        release(conn)

def reivindicar_evento(event_id, de, para):
    """Troca o status SÓ se ainda estiver em `de`; True se esta chamada venceu.

    As tasks de postar/reabrir/apagar trocavam o status sem condição.
    Durante um deploy o bot velho e o novo rodam juntos por alguns segundos:
    os dois liam o evento em 'pending_post' e os dois postavam — mensagem e
    ping em dobro (revisão de 29/10, B-19)."""
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE scheduled_events SET status=%s WHERE id=%s AND status=%s",
                  (para, event_id, de))
        venceu = c.rowcount > 0
        conn.commit()
        return venceu
    finally:
        release(conn)


def encerrar_evento_vencido(event_id):
    """Encerra evento que passou do horario e ninguem encerrou. True se encerrou.

    So' mexe se ainda estiver 'waiting'/'active': se alguem estiver lancando o
    split agora (pending_split), o UPDATE nao pega e nada se perde. Encerrado o
    evento segue aceitando split no site (vai pra lista de finalizados).
    """
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE scheduled_events SET status='finished' "
                  "WHERE id=%s AND status IN ('waiting','active')", (event_id,))
        mudou = c.rowcount > 0
        conn.commit()
        return mudou
    finally:
        release(conn)


# ── Vigia: sinal de vida do bot (o site le e avisa se parar) ──────────────────
def vigia_bater(servico='bot'):
    """Grava 'estou vivo' agora. O site confere a cada minuto e, se o bot ficar
    5 min sem bater, manda DM pro dono do servidor. Nunca levanta: falhar aqui
    so' faria o site achar que o bot caiu, que e' o aviso certo."""
    conn = None
    try:
        conn = get_connection()
        c = conn.cursor()
        c.execute("""CREATE TABLE IF NOT EXISTS vigia (
                        servico TEXT PRIMARY KEY,
                        visto_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        alerta TEXT NOT NULL DEFAULT 'ok')""")
        c.execute("""INSERT INTO vigia (servico, visto_em) VALUES (%s, NOW())
                     ON CONFLICT (servico) DO UPDATE SET visto_em = NOW()""", (servico,))
        conn.commit()
        return True
    except Exception as e:
        print(f'[vigia_bater] {e!r}', file=sys.stderr)
        return False
    finally:
        release(conn)

