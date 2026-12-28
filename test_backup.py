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


import discord

import backup as B
import database
import permissions

# ── Parte 1: o cog ───────────────────────────────────────────────────────────
print('\n-- o cog')
# Servidor, cargos e canal do próprio discord.py: a conta de quem enxerga o canal é a
# de verdade (permissão do cargo, do @everyone e do canal). No servidor todo mundo vê
# os canais; o canal da cópia é que fecha.
VER, ADMIN = 1 << 10, 1 << 3
CARGOS = {'@everyone': (VER, None), 'Membro': (0, None), 'Amigo': (0, None), 'Forasteiro': (0, None),
          'Recrutador': (0, None), 'Puxador de Conteúdo': (0, None), 'Cargo Novo': (0, None),
          'Impulsionador': (0, {'premium_subscriber': None}),      # quem dá boost no servidor
          'Líder': (0, None), 'Vice Líder': (0, None), 'Officer': (0, None), 'Sub Officer': (0, None),
          'Staff': (0, None), 'Tesoureiro': (0, None),             # Tesoureiro: tem a permissão Financeiro
          'Dono': (ADMIN, None), 'KOBRA': (0, {'bot_id': '99'})}
STAFF = {'Líder', 'Vice Líder', 'Officer', 'Sub Officer', 'Staff'}


class Canal(discord.TextChannel):
    """Canal de verdade; só o envio é anotado em vez de ir ao Discord."""

    async def send(self, texto=None, file=None, **kw):
        self.enviados.append((texto, file))


def servidor(nome_do_canal, quem_ve, cargos=CARGOS, canal_id=77):
    """(servidor, canal): o canal fecha para o @everyone e abre para quem_ve."""
    estado = types.SimpleNamespace(self_id=99, shard_count=None, cache_guild_expressions=False,
                                   member_cache_flags=discord.MemberCacheFlags.none())
    guild = discord.Guild(state=estado, data={'id': '1', 'name': 'Servidor de teste', 'owner_id': '9000', 'roles': [
        {'id': str(i), 'name': nome, 'position': i, 'permissions': str(permissoes), 'color': 0, 'hoist': False,
         'managed': bool(tags), 'mentionable': False, **({'tags': tags} if tags else {})}
        for i, (nome, (permissoes, tags)) in enumerate(cargos.items(), start=1)]})
    ids = {r.name: str(r.id) for r in guild.roles}
    fecha = [] if '@everyone' in quem_ve else [{'id': '1', 'type': 0, 'allow': '0', 'deny': str(VER)}]
    canal = Canal(state=estado, guild=guild, data={
        'id': str(canal_id), 'type': 0, 'name': nome_do_canal, 'position': 0, 'permission_overwrites': fecha + [
            {'id': ids[n], 'type': 0, 'allow': str(VER), 'deny': '0'} for n in quem_ve if n != '@everyone']})
    canal.enviados = []
    guild._add_channel(canal)
    return guild, canal


alertas = []


async def alerta_falso(guild, titulo, detalhe):
    alertas.append((titulo, detalhe))

B.alertar_financeiro = alerta_falso


def rodar(guild, resumo=None, configurado=None):
    resumo = resumo or {'linhas': {'players': 213, 'transactions': 2050}, 'saldo_total': 1500000.0, 'bytes': 4096}
    configurado = configurado or {'channel_financeiro': '77'}

    async def run_db(fn, *a, **kw):
        if fn is B.gerar_backup:
            return b'\x1f\x8bconteudo', resumo
        return configurado.get(a[0])
    orig = database.run_db, database.get_permission_roles
    database.run_db = run_db
    database.get_permission_roles = lambda p: ['Líder', 'Vice Líder', 'Tesoureiro']
    permissions.invalidar()
    try:
        cog = B.BackupCog.__new__(B.BackupCog)
        return asyncio.run(cog.fazer_backup(guild))
    finally:
        database.run_db, database.get_permission_roles = orig
        permissions.invalidar()


guild, fin = servidor('financeiro', {'Líder', 'KOBRA'})
ok, texto = rodar(guild)
checar(ok and len(fin.enviados) == 1, f'canal privado: posta ({texto})')
msg, arq = fin.enviados[0] if fin.enviados else ('', None)
checar(arq is not None and arq.filename.startswith('xnomercy-backup-') and arq.filename.endswith('.json.gz'),
       f'com o arquivo .json.gz ({getattr(arq, "filename", None)})')
checar('213 players' in msg and '1,500,000 prata' in msg, 'e o resumo (players e saldo total) na mensagem')

for quem in ('@everyone', 'Membro', 'Amigo', 'Forasteiro'):
    guild, aberto = servidor('logs', {quem, 'Líder'})
    alertas.clear()
    ok, texto = rodar(guild)
    checar(not ok and aberto.enviados == [] and alertas,
           f'canal visivel pra {quem}: NAO posta e avisa a lideranca')

# SEG-19: a lista era só a dos três proibidos, e qualquer cargo com outro nome passava.
print('\n-- só a staff pode enxergar o canal da cópia')
guild, todos_ok = servidor('financeiro', STAFF | {'Tesoureiro', 'KOBRA'})
ok, texto = rodar(guild)
checar(ok and todos_ok.enviados, f'staff, quem tem a permissão Financeiro, bot e administrador podem ver ({texto})')
for quem in ('Cargo Novo', 'Impulsionador', 'Recrutador', 'Puxador de Conteúdo'):
    guild, aberto = servidor('financeiro', STAFF | {quem})
    alertas.clear()
    ok, texto = rodar(guild)
    checar(not ok and aberto.enviados == [] and quem in texto and alertas and quem in alertas[0][1],
           f'{quem} vê o canal: não posta, e diz qual cargo é ({texto!r})')
checar('/configurar_canal' in texto and '/configurar_canal' in alertas[0][1], 'e diz o que fazer, com um comando que existe')
guild, aberto = servidor('financeiro', {'Líder'}, {**CARGOS, 'Membro': (ADMIN, None)})
ok, texto = rodar(guild)
checar(not ok and aberto.enviados == [], f'Membro com permissão de administrador continua recusado ({texto!r})')
muitos = {f'Cargo com um nome bem comprido {i:03d}': (0, None) for i in range(200)}
guild, aberto = servidor('financeiro', set(muitos), {**CARGOS, **muitos})
alertas.clear()
ok, texto = rodar(guild)
checar(not ok and len(texto) < 1000 and len(alertas[0][1]) < 1500, f'com muitos cargos, a resposta ainda cabe ({len(texto)} letras)')

# O aviso mandava configurar o channel_backup, e nenhum comando fazia isso.
import welcome
funcoes =[c.value for c in welcome.WelcomeCog.configurar_canal._params['funcao'].choices]
checar('channel_backup' in funcoes, f'/configurar_canal tem a cópia do banco na lista ({funcoes})')
gravado, dito = {}, []


async def gravar(fn, *a):
    gravado.update({a[0]: a[1]})


async def dizer(texto=None, **k):
    dito.append(texto)


async def adiar(**k):
    pass
interacao = types.SimpleNamespace(user=None, response=types.SimpleNamespace(defer=adiar, send_message=dizer),
                                  followup=types.SimpleNamespace(send=dizer))
guild, separado = servidor('copia-do-banco', {'Líder'}, canal_id=88)
orig = database.run_db, welcome.is_financial
database.run_db, welcome.is_financial = gravar, lambda m: True
try:
    asyncio.run(welcome.WelcomeCog.configurar_canal.callback(
        welcome.WelcomeCog.__new__(welcome.WelcomeCog), interacao, 'channel_backup', separado))
except Exception as e:
    print(f'  (o comando quebrou: {e!r})')
finally:
    database.run_db, welcome.is_financial = orig
checar(gravado == {'channel_backup': '88'} and dito and 'Cópia do banco' in dito[0], f'e grava o canal escolhido ({gravado}, {dito})')
ok, texto = rodar(guild, configurado={'channel_financeiro': '77', **gravado})
checar(ok and separado.enviados, f'daí em diante a cópia vai para ele ({texto})')

guild, fin2 = servidor('financeiro', {'Líder'})
rodar(guild, {'linhas': {'players': 1, 'regear_pedidos': 481, 'advertencias': 12},
              'saldo_total': 0.0, 'bytes': 10, 'sem_copia': ['tabela_nova']})
msg2 = fin2.enviados[0][0] if fin2.enviados else ''
checar('481 pedidos de regear' in msg2 and '12 advertências' in msg2,
       'a mensagem conta os pedidos de regear e as advertências')
checar('⚠️' in msg2 and 'tabela_nova' in msg2,
       f'tabela que nao esta em nenhuma lista aparece na mensagem ({msg2[-160:]!r})')
checar('⚠️' not in msg, 'sem tabela nova, sem aviso')

# UX-9: a falha mostrava o erro técnico, em inglês, no /backup_agora e no #financeiro.
print('\n-- a cópia falha: o que fazer para a pessoa, o erro técnico no log')
import contextlib
import io


async def quebra(self, guild):
    raise RuntimeError('network error 42')


def falhar(usar):
    """Roda com a cópia falhando. Devolve (o que alguém leu, o que foi para o log de erros)."""
    dito.clear()
    alertas.clear()
    orig = B.BackupCog.fazer_backup, B.is_financial, B.BackupCog._get_guild
    B.BackupCog.fazer_backup, B.is_financial, B.BackupCog._get_guild = quebra, lambda m: True, lambda self: guild
    try:
        with contextlib.redirect_stderr(io.StringIO()) as log:
            asyncio.run(usar(B.BackupCog.__new__(B.BackupCog)))
    finally:
        B.BackupCog.fazer_backup, B.is_financial, B.BackupCog._get_guild = orig
    return ' '.join(dito + [d for _, d in alertas]), log.getvalue()


interacao.guild = guild
for onde, usar in (('/backup_agora', lambda cog: B.BackupCog.backup_agora.callback(cog, interacao)),
                   ('cópia diária', lambda cog: B.BackupCog.backup_diario.coro(cog))):
    lido, log = falhar(usar)
    checar('de novo' in lido and 'avise quem cuida do bot' in lido and 'network error' not in lido,
           f'{onde}: diz o que fazer, sem o erro técnico ({lido!r})')
    checar('network error 42' in log, f'{onde}: o erro técnico sai no log de erros ({log!r})')

print('\n-- o bot estava fora às 4h (V3-17)')
import datetime


def ligar(horas, estado={}):
    """Liga o bot com a última cópia feita há `horas` (None: nunca). Devolve quantas cópias saíram."""
    guild, canal = servidor('financeiro', {'Líder', 'KOBRA'})
    agora = datetime.datetime.now(datetime.timezone.utc)
    guardado = {'channel_financeiro': '77'}
    if horas is not None:
        guardado['backup_ultimo'] = (agora - datetime.timedelta(hours=horas)).isoformat()

    async def run_db(fn, *a, **kw):
        if fn is B.gerar_backup:
            return b'x', {'linhas': {}, 'saldo_total': 0.0, 'bytes': 9}
        if fn is database.set_config:
            guardado[a[0]] = a[1]
            return None
        return guardado.get(a[0], '')

    async def pronto(): pass
    orig = database.run_db, database.get_permission_roles, B.BackupCog._get_guild
    database.run_db, database.get_permission_roles = run_db, lambda p: ['Líder', 'Vice Líder', 'Tesoureiro']
    B.BackupCog._get_guild = lambda self: guild
    permissions.invalidar()
    cog = B.BackupCog.__new__(B.BackupCog)
    cog.bot = types.SimpleNamespace(wait_until_ready=pronto)
    try:
        asyncio.run(B.BackupCog.antes_do_backup(cog))
        ligar.de_novo = asyncio.run(B.BackupCog.antes_do_backup(cog))
    finally:
        database.run_db, database.get_permission_roles, B.BackupCog._get_guild = orig
        permissions.invalidar()
    return len(canal.enviados)


checar(ligar(25) == 1, 'última cópia há 25 h: faz uma ao ligar, e só uma')
checar(ligar(None) == 1, 'nunca anotou nenhuma: faz uma')
checar(ligar(3) == 0, 'cópia de 3 h atrás: não repete a cada reinício')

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
# V3-02 (28/12/2026): a copia levava uma tabela que nenhum codigo cria mais, e num banco
# novo a restauracao parava nela sem gravar nada.
mortas = sorted(set(B.TABELAS) - no_codigo) if (AQUI.parent / 'SITE XNOMERCY CLAUDE').exists() else []
checar(not mortas, f'toda tabela da copia ainda e criada por algum codigo ({mortas or "todas"})')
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
