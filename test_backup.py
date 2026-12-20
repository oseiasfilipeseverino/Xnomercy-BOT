"""Copia diaria do banco: so' em canal da lideranca, e restaura igual ao original.

Em 30/09 o banco estava sem backup nenhum (a unica copia do Railway tinha
vencido em 22/09). backup.py posta a copia no #financeiro todo dia;
restaurar_backup.py volta ela. Backup que nunca foi restaurado nao e' backup.

Parte 1 (sem banco): o cog com Discord de mentira.
Parte 2 (DATABASE_URL): gera a copia DE VERDADE (so' leitura), restaura em
TABELAS TEMPORARIAS (so' desta conexao) e compara com as reais, linha a linha.
Uso:  python test_backup.py
"""
import asyncio
import gzip
import json
import os
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import backup as B
import database

# ── Parte 1: o cog ───────────────────────────────────────────────────────────
print('\n-- o cog')
TODOS = types.SimpleNamespace(name='@everyone')
CARGOS = {n: types.SimpleNamespace(name=n) for n in ('Membro', 'Amigo', 'Forasteiro', 'Lider')}


class Canal:
    def __init__(self, nome, quem_ve):
        self.name, self.mention, self._ve = nome, f'#{nome}', set(quem_ve)
        self.enviados = []

    def permissions_for(self, cargo):
        return types.SimpleNamespace(view_channel=cargo.name in self._ve)

    async def send(self, texto=None, file=None, **kw):
        self.enviados.append((texto, file))


alertas = []


async def alerta_falso(guild, titulo, detalhe):
    alertas.append(titulo)

B.alertar_financeiro = alerta_falso


def rodar(canal, resumo=None):
    guild = types.SimpleNamespace(default_role=TODOS, roles=list(CARGOS.values()),
                                  get_channel=lambda cid: canal)
    resumo = resumo or {'linhas': {'players': 213, 'transactions': 2050}, 'saldo_total': 1500000.0, 'bytes': 4096}

    async def run_db(fn, *a, **kw):
        if fn is B.gerar_backup:
            return b'\x1f\x8bconteudo', resumo
        return {'channel_backup': None, 'channel_financeiro': '77'}.get(a[0])
    orig = database.run_db
    database.run_db = run_db
    try:
        cog = B.BackupCog.__new__(B.BackupCog)
        return asyncio.run(cog.fazer_backup(guild))
    finally:
        database.run_db = orig


fin = Canal('financeiro', {'Lider'})
ok, texto = rodar(fin)
checar(ok and len(fin.enviados) == 1, f'canal privado: posta ({texto})')
msg, arq = fin.enviados[0] if fin.enviados else ('', None)
checar(arq is not None and arq.filename.startswith('xnomercy-backup-') and arq.filename.endswith('.json.gz'),
       f'com o arquivo .json.gz ({getattr(arq, "filename", None)})')
checar('213 jogadores' in msg and '1,500,000 prata' in msg, 'e o resumo (jogadores e saldo total) na mensagem')

for quem in ('@everyone', 'Membro', 'Amigo', 'Forasteiro'):
    aberto = Canal('logs', {quem, 'Lider'})
    alertas.clear()
    ok, texto = rodar(aberto)
    checar(not ok and aberto.enviados == [] and alertas,
           f'canal visivel pra {quem}: NAO posta e avisa a lideranca')

fin2 = Canal('financeiro', {'Lider'})
rodar(fin2, {'linhas': {'players': 1, 'regear_pedidos': 481, 'advertencias': 12},
             'saldo_total': 0.0, 'bytes': 10, 'sem_copia': ['tabela_nova']})
msg2 = fin2.enviados[0][0] if fin2.enviados else ''
checar('481 pedidos de regear' in msg2 and '12 advertências' in msg2,
       'a mensagem conta os pedidos de regear e as advertências')
checar('⚠️' in msg2 and 'tabela_nova' in msg2,
       f'tabela que nao esta em nenhuma lista aparece na mensagem ({msg2[-160:]!r})')
checar('⚠️' not in msg, 'sem tabela nova, sem aviso')

# BUG-E1 (revisao de dezembro): a lista fixa deixava de fora regear, advertencias
# e a fila de registro. Toda tabela que o codigo cria tem que estar numa das listas.
print('\n-- nenhuma tabela esquecida')
import re
AQUI = pathlib.Path(__file__).parent
SITE = AQUI.parent / 'SITE XNOMERCY CLAUDE'
CRIA = re.compile(r'CREATE TABLE IF NOT EXISTS\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(')


def criadas(pasta):
    return {m.group(1) for arq in pasta.glob('*.py') if not arq.name.startswith('test')
            for m in CRIA.finditer(arq.read_text(encoding='utf-8'))}


fora = set(getattr(B, 'FORA', ()))
no_codigo = criadas(AQUI) | (criadas(SITE) if SITE.is_dir() else set())
if not SITE.is_dir():
    print('  (sem a pasta do site: so as tabelas do bot)')
esquecidas = sorted(no_codigo - set(B.TABELAS) - fora)
checar(not esquecidas, f'toda tabela criada no codigo esta no backup ou na lista de fora ({esquecidas or "todas"})')
checar(not set(B.TABELAS) & fora, 'nenhuma tabela nas duas listas')
NOVAS = ('advertencias', 'advertencia_fila', 'regear_pedidos', 'regear_itens', 'regear_compra_marca', 'registro_fila')
checar(all(t in B.TABELAS for t in NOVAS), 'regear, advertencias e a fila de registro vao no backup')
checar('vigia' in fora, 'a vigia fica de fora (sinal de vida do bot, refeito a cada minuto)')

# ── Parte 2: a copia de verdade e a volta ────────────────────────────────────
if not os.environ.get('DATABASE_URL'):
    print('\n  (sem DATABASE_URL: parte do banco pulada)')
else:
    import restaurar_backup as R
    import advertencias as AD
    import regear
    print('\n-- gerar a copia do banco real (so leitura)')
    # As tabelas que o bot e o site criam ao ligar, com uma linha cada, e uma que
    # ninguem conhece (tem que aparecer no aviso). Tudo sai no fim.
    regear.init_tabelas()
    database.vigia_bater()
    c0conn = database.get_connection()
    c0 = c0conn.cursor()
    AD._criar_tabela(c0)
    AD._criar_fila(c0)
    c0.execute('''CREATE TABLE IF NOT EXISTS regear_compra_marca (
        item_id INTEGER NOT NULL, idx INTEGER NOT NULL, unidade INTEGER NOT NULL,
        marcado_por TEXT DEFAULT '', marcado_em TIMESTAMP DEFAULT NOW(),
        PRIMARY KEY (item_id, idx, unidade))''')
    c0.execute('CREATE TABLE IF NOT EXISTS tabela_nova_teste (x INTEGER)')
    c0.execute("INSERT INTO advertencias (player, motivo) VALUES ('TesteBackup', 'teste do backup') RETURNING id")
    adv_id = c0.fetchone()[0]
    c0.execute("INSERT INTO advertencia_fila (nicks, motivo, status) VALUES ('TesteBackup', 'teste', 'feito') RETURNING id")
    fila_id = c0.fetchone()[0]
    c0.execute("INSERT INTO regear_pedidos (channel_id, discord_id, username, status) "
               "VALUES ('TB900001', '1', 'TesteBackup', 'aprovado') RETURNING id")
    ped_id = c0.fetchone()[0]
    c0.execute("INSERT INTO regear_itens (pedido_id, tipo, titulo, tier, morte_id) "
               "VALUES (%s, 'build', 'x', 8, 777000111) RETURNING id", (ped_id,))
    item_id = c0.fetchone()[0]
    c0.execute("INSERT INTO regear_compra_marca (item_id, idx, unidade, marcado_por) VALUES (%s, 0, 0, 'TesteBackup')",
               (item_id,))
    c0.execute("INSERT INTO registro_fila (discord_id, guild_id, nick, origem, pedido_por, channel_id) "
               "VALUES ('TB1', 'g', 'TesteBackup', 'site', 'x', 'c')")
    c0conn.commit()

    def limpar():
        # No fim do arquivo: a comparação lá embaixo precisa das linhas reais.
        c0.execute('DELETE FROM advertencias WHERE id=%s', (adv_id,))
        c0.execute('DELETE FROM advertencia_fila WHERE id=%s', (fila_id,))
        c0.execute('DELETE FROM regear_compra_marca WHERE item_id=%s', (item_id,))
        c0.execute('DELETE FROM regear_itens WHERE id=%s', (item_id,))
        c0.execute('DELETE FROM regear_pedidos WHERE id=%s', (ped_id,))
        c0.execute("DELETE FROM registro_fila WHERE discord_id='TB1'")
        c0.execute('DROP TABLE IF EXISTS tabela_nova_teste')
        c0conn.commit()
        database.release(c0conn)

    import atexit
    atexit.register(limpar)
    conteudo, resumo = B.gerar_backup()
    doc = json.loads(gzip.decompress(conteudo))
    checar(doc['formato'] == 'xnomercy-backup-1', 'formato marcado')
    faltando = [t for t in ('players', 'transactions', 'scheduled_events', 'slot_assignments',
                            'pending_splits', 'energy_records', 'member_departures') if t not in doc['tabelas']]
    checar(not faltando, f'tem as tabelas de dinheiro e evento ({faltando or "todas"})')
    sem_linha = [t for t in NOVAS if not doc['tabelas'].get(t, {}).get('linhas')]
    checar(not sem_linha, f'leva regear, advertencias e a fila de registro, com as linhas ({sem_linha or "todas"})')
    checar('vigia' not in doc['tabelas'], 'a vigia nao vai na copia')
    checar('tabela_nova_teste' in resumo.get('sem_copia', ()) and 'vigia' not in resumo.get('sem_copia', ()),
           f'tabela que ninguem conhece entra no aviso; as de fora, nao ({resumo.get("sem_copia")})')
    checar('password_hash' not in json.dumps(doc), 'hash de senha NAO esta no arquivo')
    checar(not any(t in doc['tabelas'] for t in ('prices_cache', 'items_catalog', 'item_recipes')),
           'precos e catalogo ficam de fora (o sistema refaz)')
    checar(resumo['bytes'] < B.LIMITE_ARQUIVO, f'cabe no Discord ({resumo["bytes"] / 1024:.0f} KB)')

    print('\n-- restaurar em tabelas temporarias e comparar com as reais')
    conn = database.get_connection()
    conn.rollback()
    c = conn.cursor()
    for t in doc['tabelas']:
        c.execute(f'CREATE TEMP TABLE {t} (LIKE public.{t})')   # sem defaults: nao toca sequencia real
    conn.commit()
    c.execute("SELECT relpersistence FROM pg_class WHERE oid = 'players'::regclass")
    checar(c.fetchone()[0] == 't', 'o teste usa tabelas temporarias')
    feitas = R.restaurar(conn, doc)
    checar(all(feitas.get(t) == len(v['linhas']) for t, v in doc['tabelas'].items()),
           f'restaurou todas as linhas ({sum(feitas.values())})')
    diferentes = {}
    for t, v in doc['tabelas'].items():
        # O status de evento ou advertência que esperava o bot muda de propósito ao restaurar (_desarmar).
        cols = ', '.join(col for col in v['colunas']
                         if (t, col) not in (('scheduled_events', 'status'), ('advertencia_fila', 'status')))
        c.execute(f'SELECT count(*) FROM (SELECT {cols} FROM pg_temp.{t} EXCEPT SELECT {cols} FROM public.{t}) x')
        n = c.fetchone()[0]
        if n:
            diferentes[t] = n
    checar(not diferentes,
           f'cada linha restaurada e\' identica a uma linha real ({diferentes or "todas"}) '
           '— se falhar so\' em players/purge_strikes, alguem mexeu no saldo durante o teste')
    c.execute('SELECT password_hash FROM pg_temp.app_users')
    hs = {r[0] for r in c.fetchall()}
    checar(hs <= {R.SENHA_BLOQUEADA}, 'login de usuario/senha volta BLOQUEADO')
    # Sem commit: garante a recusa mesmo com o banco de teste sem jogadores, e o rollback tira.
    c.execute("INSERT INTO pg_temp.players (discord_id, username, balance, total_earned) VALUES ('dup', 'x', 0, 0)")
    try:
        R.restaurar(conn, doc)
        checar(False, 'restaurar por cima de dados recusa')
    except RuntimeError as e:
        checar('duplicaria' in str(e), 'restaurar por cima de dados recusa (duplicaria)')
    conf = dict((t, (a, b)) for t, a, b in R.conferir(conn, doc))
    checar(conf['players'][0] == conf['players'][1], '--conferir compara copia e banco')
    conn.close()

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: copia so\' em canal privado, e volta igual')
