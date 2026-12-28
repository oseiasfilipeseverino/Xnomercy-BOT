"""Backup volta num banco novo, pelo procedimento do próprio script (31/10/2026).

Antes: num banco criado pelo bot, a restauração batia nas configurações iniciais e não
gravava nada; sem as tabelas do site, pulava e dizia "Pronto". Executa o script de
verdade, em linha de comando, em bancos criados pelo init real.

Só roda pela testes_banco.py.  Uso: python testes_banco.py test_restaurar_real.py
"""
import gzip
import json
import os
import pathlib
import ssl
import subprocess
import sys
import tempfile
from urllib.parse import urlparse, urlunparse

if not os.environ.get('XNM_BANCO_DESCARTAVEL'):
    print('  (fora da testes_banco.py: pulado)')
    sys.exit(0)
url = urlparse(os.environ['DATABASE_URL'])
assert url.hostname in ('127.0.0.1', 'localhost', '::1', 'postgres'), 'banco não é local'
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import pg8000.dbapi
ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE


def abre(banco):
    conn = pg8000.dbapi.connect(host=url.hostname, port=url.port, user=url.username, password=url.password,
                                database=banco, ssl_context=ctx)
    conn.autocommit = True
    return conn


def q(banco, s, *a):
    conn = abre(banco)
    k = conn.cursor()
    k.execute(s, a)
    r = k.fetchall() if k.description else []
    conn.close()
    return r


def env(banco):
    return dict(os.environ, DATABASE_URL=urlunparse(url._replace(path='/' + banco)))


AQUI = pathlib.Path(__file__).parent
SITE_MINIMO = """
k.execute("CREATE TABLE IF NOT EXISTS energy_records (id SERIAL PRIMARY KEY, recorded_at TIMESTAMP NOT NULL, player TEXT NOT NULL, reason TEXT DEFAULT '', amount INTEGER DEFAULT 0, UNIQUE(recorded_at, player, amount))")
k.execute("CREATE TABLE IF NOT EXISTS app_users (id SERIAL PRIMARY KEY, username TEXT UNIQUE, password_hash TEXT NOT NULL, is_admin INTEGER DEFAULT 0, access_tracker INTEGER DEFAULT 1, access_craft INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT NOW())")
k.execute("CREATE TABLE IF NOT EXISTS site_config (key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')")
k.execute("CREATE TABLE IF NOT EXISTS site_sections (id SERIAL PRIMARY KEY)")
k.execute("CREATE TABLE IF NOT EXISTS regear_compra_marca (item_id INTEGER NOT NULL, idx INTEGER NOT NULL, unidade INTEGER NOT NULL, marcado_por TEXT DEFAULT '', marcado_em TIMESTAMP DEFAULT NOW(), PRIMARY KEY (item_id, idx, unidade))")
k.execute("INSERT INTO site_config VALUES ('color_bg','#000') ON CONFLICT DO NOTHING")
"""
# O que o bot cria ao ligar: o init_db e as tabelas que os cogs criam no cog_load.
BOT_LIGADO = ('import database, regear, advertencias\n'
              'database.init_db()\nregear.init_tabelas()\nadvertencias._criar_tabelas()\n')


def criar(banco, com_site=True):
    conn = abre(url.path.lstrip('/'))
    conn.cursor().execute('DROP DATABASE IF EXISTS ' + banco)
    conn.cursor().execute('CREATE DATABASE ' + banco)
    conn.close()
    codigo = BOT_LIGADO + 'c = database.get_connection(); k = c.cursor()\n'
    codigo += (SITE_MINIMO if com_site else '') + 'c.commit()\n'
    p = subprocess.run([sys.executable, '-c', codigo], env=env(banco), cwd=AQUI, capture_output=True,
                       text=True, encoding='utf-8', errors='replace', timeout=120)
    if p.returncode != 0:
        checar(False, f'banco {banco} criado como o bot e o site criam ({p.stderr[-300:]})')
        raise SystemExit(1)


def rodar(banco, arq, modo='--restaurar'):
    return subprocess.run([sys.executable, 'restaurar_backup.py', str(arq), modo], env=env(banco), cwd=AQUI,
                          capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)


print('\n-- origem com dados, cópia pelo backup real')
criar('orig_bk')
for s in ("INSERT INTO players(discord_id,username,balance,total_earned) VALUES ('1','Ana',123456785,5),('2','Bruno',1000.5,7)",
          "INSERT INTO transactions(discord_id,amount,type) VALUES ('1',5,'loot'),('2',7,'loot')",
          "INSERT INTO energy_records(recorded_at,player,amount) VALUES (NOW(),'Ana',-3)",
          "INSERT INTO app_users(username,password_hash) VALUES ('tester','hash-real')",
          "UPDATE guild_config SET value='7' WHERE key='guild_tax'",
          "INSERT INTO site_config VALUES ('broadcast_pending','mensagem antiga'),('broadcast_cargos','[]')",
          "INSERT INTO scheduled_events(title,channel_id,slots,scheduled_time,status,created_by) VALUES ('Antigo','1','[]','2026-01-01T00:00','pending_post','x'),('Vale','1','[]','2026-01-01T00:00','waiting','x')",
          # BUG-E1: regear, advertências e a fila de registro também voltam.
          "INSERT INTO advertencias(player,motivo) VALUES ('Ana','faltou na CTA')",
          "INSERT INTO advertencia_fila(nicks,motivo,status) VALUES ('Ana','na fila','pendente'),('Bruno','já foi','feito'),('Carla','no meio','enviando')",
          "INSERT INTO regear_pedidos(channel_id,discord_id,username,status) VALUES ('500','1','Ana','aprovado')",
          "INSERT INTO regear_itens(pedido_id,tipo,titulo,tier,morte_id) VALUES (1,'build','x',8,555)",
          "INSERT INTO regear_compra_marca(item_id,idx,unidade,marcado_por) VALUES (1,0,0,'Bruno')",
          "INSERT INTO registro_fila(discord_id,guild_id,nick,origem,pedido_por,channel_id) VALUES ('3','g','Carla','site','x','c')"):
    q('orig_bk', s)
NOVAS = ('advertencias', 'advertencia_fila', 'regear_pedidos', 'regear_itens', 'regear_compra_marca', 'registro_fila')
pasta = pathlib.Path(tempfile.mkdtemp(prefix='xnm_bk_'))
arq = pasta / 'copia.json.gz'
p = subprocess.run([sys.executable, '-c', "import backup,sys; open(sys.argv[1],'wb').write(backup.gerar_backup()[0])", str(arq)],
                   env=env('orig_bk'), cwd=AQUI, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
checar(p.returncode == 0 and arq.exists(), f'cópia gerada {p.stderr[-300:]}')
doc = json.loads(gzip.open(arq, 'rt', encoding='utf-8').read())

print('\n-- banco novo sem as tabelas do site')
criar('sem_site', com_site=False)
p = rodar('sem_site', arq)
checar(p.returncode != 0 and 'faltam no destino' in p.stderr + p.stdout and 'Pronto' not in p.stdout,
       'recusa e diz o que falta, sem dizer "Pronto"')
checar(q('sem_site', 'SELECT count(*) FROM players')[0][0] == 0, 'nada foi gravado')

print('\n-- procedimento completo em banco novo, com as configurações iniciais')
criar('dest_bk')
p = rodar('dest_bk', arq)
checar(p.returncode == 0 and 'Pronto' in p.stdout, f'restaura ({(p.stdout + p.stderr)[-300:]})')
checar(float(q('dest_bk', 'SELECT SUM(balance) FROM players')[0][0]) == 123457785.5, 'saldo total igual ao da origem')
checar('saldo total conferido' in p.stdout, 'o script confere e mostra o saldo')
checar(q('dest_bk', "SELECT value FROM guild_config WHERE key='guild_tax'")[0][0] == '7', 'a configuração da cópia substitui a inicial')
difere = [t for t, d in doc['tabelas'].items() if q('dest_bk', 'SELECT count(*) FROM ' + t)[0][0] != len(d['linhas'])]
checar(not difere, f'todas as tabelas com as linhas da cópia ({difere})')
voltaram = {t: q('dest_bk', 'SELECT count(*) FROM ' + t)[0][0] for t in NOVAS}
checar(voltaram == {t: q('orig_bk', 'SELECT count(*) FROM ' + t)[0][0] for t in NOVAS} and all(voltaram.values()),
       f'regear, advertências e a fila de registro voltam ({voltaram})')
checar(q('dest_bk', 'SELECT password_hash FROM app_users')[0][0] == '!', 'login volta bloqueado')

print('\n-- cópia antiga, com uma tabela que nenhum código cria mais (V3-02)')
antiga = json.loads(json.dumps(doc))
antiga['tabelas']['albion_guild_members'] = {'colunas': ['albion_id', 'name'], 'linhas': [['a1', 'Ana'], ['b2', 'Bia']]}
arq_antiga = pasta / 'antiga.json.gz'
arq_antiga.write_bytes(gzip.compress(json.dumps(antiga, ensure_ascii=False).encode('utf-8')))
criar('dest_antigo')
p2 = rodar('dest_antigo', arq_antiga)
checar(p2.returncode == 0 and 'Pronto' in p2.stdout, f'cópia antiga volta num banco novo ({(p2.stdout + p2.stderr)[-200:]})')
checar(float(q('dest_antigo', 'SELECT COALESCE(SUM(balance), 0) FROM players')[0][0]) == 123457785.5, 'com os saldos certos')
checar('albion_guild_members' in p2.stdout and '2 linha' in p2.stdout, 'e avisa o que ficou de fora')
antiga['tabelas']['tabela_misteriosa'] = {'colunas': ['x'], 'linhas': [[1]]}
arq_antiga.write_bytes(gzip.compress(json.dumps(antiga, ensure_ascii=False).encode('utf-8')))
criar('dest_misterio')
p2 = rodar('dest_misterio', arq_antiga)
checar(p2.returncode != 0 and 'faltam no destino: tabela_misteriosa' in p2.stdout + p2.stderr,
       'tabela que ele não conhece continua parando a restauração')
checar(q('dest_misterio', 'SELECT count(*) FROM players')[0][0] == 0, 'sem gravar nada')

print('\n-- o que estava na fila não dispara')
checar(q('dest_bk', "SELECT value FROM site_config WHERE key='broadcast_pending'")[0][0] == '', 'mensagem em massa antiga não reenvia')
est = dict(q('dest_bk', 'SELECT title, status FROM scheduled_events'))
checar(est == {'Antigo': 'finished', 'Vale': 'waiting'}, f'evento esperando o bot é desarmado, o resto fica ({est})')
fila = dict(q('dest_bk', 'SELECT motivo, status FROM advertencia_fila'))
checar(fila == {'na fila': 'desarmado', 'já foi': 'feito', 'no meio': 'desarmado'},
       f'advertência que estava na fila não manda DM de novo ({fila})')
checar('advertência' in p.stdout and 'na fila' in p.stdout, 'e o script avisa qual foi desarmada')

print('\n-- depois de restaurar')
nid = q('dest_bk', "INSERT INTO scheduled_events(title,channel_id,slots,scheduled_time,created_by) VALUES ('Novo','1','[]','2026-01-01T00:00','x') RETURNING id")[0][0]
checar(nid == 3, f'sequência continua depois dos restaurados (id {nid})')
p = rodar('dest_bk', arq)
checar(p.returncode != 0 and 'duplicaria' in p.stderr + p.stdout, 'restaurar de novo por cima recusa')

print()
if falhas:
    print(f'{len(falhas)} FALHA(S)')
    sys.exit(1)
print('tudo ok')
