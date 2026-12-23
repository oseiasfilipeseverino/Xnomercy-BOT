"""As conexões guardadas do bot, com o pg8000 e o Postgres de verdade (PERF-08).

Toda gravação de prata passa por aqui. Prova que, sem o SELECT 1 a cada uso:
- o que ficou sem commit não aparece no próximo uso da mesma conexão;
- um comando que deu erro não estraga o próximo uso;
- a conexão que o servidor derrubou não volta, e a que ficou parada é trocada sozinha.

Só roda pela testes_banco.py (Postgres descartável).
Uso:  python testes_banco.py test_pool_real.py
"""
import os
import sys
import time
from urllib.parse import urlparse

if not os.environ.get('XNM_BANCO_DESCARTAVEL'):
    print('  (fora da testes_banco.py: pulado)')
    sys.exit(0)
assert urlparse(os.environ['DATABASE_URL']).hostname in ('127.0.0.1', 'localhost', '::1', 'postgres'), 'banco não é local'

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import database as D  # noqa: E402

CHAVE = 'teste_pool'


def esvaziar():
    while D._pool:
        item = D._pool.pop()
        (item[0] if isinstance(item, tuple) else item).close()


def ler(c):
    k = c.cursor()
    k.execute('SELECT value FROM guild_config WHERE key=%s', (CHAVE,))
    return k.fetchone()


def pid(c):
    k = c.cursor()
    k.execute('SELECT pg_backend_pid()')
    return k.fetchone()[0]


def derrubar(numero):
    """O servidor fecha a conexão, como num restart do Postgres."""
    c = D.pg8000.dbapi.connect(**ligar)
    c.autocommit = True
    c.cursor().execute('SELECT pg_terminate_backend(%s)', (numero,))
    c.close()
    time.sleep(0.3)


u = urlparse(os.environ['DATABASE_URL'])
ligar = dict(host=u.hostname, port=u.port or 5432, database=u.path[1:], user=u.username, password=u.password,
             ssl_context=True, timeout=15)
esvaziar()

print('\n-- idas ao banco')
c = D.get_connection()
ler(c)
D.release(c)
idas = []
if hasattr(D, '_Conexao'):
    simples, sem_nome = D._Conexao.execute_simple, D._Conexao.execute_unnamed
    D._Conexao.execute_simple = lambda self, sql: idas.append(sql) or simples(self, sql)
    D._Conexao.execute_unnamed = lambda self, sql, *a, **k: idas.append(sql) or sem_nome(self, sql, *a, **k)
d = D.get_connection()
ler(d)
D.release(d)
if hasattr(D, '_Conexao'):
    D._Conexao.execute_simple, D._Conexao.execute_unnamed = simples, sem_nome
checar(d is c, 'a conexão é reaproveitada')
checar(len(idas) == 3 and idas[0] == 'begin transaction' and 'SELECT value' in idas[1] and idas[2] == 'ROLLBACK',
       f'uma leitura: abre, lê e desfaz, sem SELECT 1 ({idas})')

print('\n-- o que ficou sem commit não vaza')
c = D.get_connection()
c.cursor().execute('INSERT INTO guild_config (key, value) VALUES (%s, %s)', (CHAVE, 'sem commit'))
checar(ler(c) is not None, 'quem gravou enxerga')
D.release(c)
d = D.get_connection()
visto = ler(d)
d.commit()
D.release(d)
c = D.get_connection()
checar(d is c and visto is None and ler(c) is None, f'o próximo uso da mesma conexão não vê, nem se der commit ({visto})')
D.release(c)

print('\n-- comando com erro')
c = D.get_connection()
try:
    c.cursor().execute('SELECT coluna_que_nao_existe FROM guild_config')
except Exception as e:
    print(f'  (erro esperado: {type(e).__name__})')
D.release(c)
d = D.get_connection()
try:
    ler(d)
    bom = True
except Exception as e:
    bom = repr(e)
checar(d is c and bom is True, f'a conexão volta limpa e serve de novo ({bom})')
D.release(d)

print('\n-- o servidor derrubou a conexão')
c = D.get_connection()
numero = pid(c)
D.release(c)
derrubar(numero)
erros = 0
for _ in range(3):
    c = D.get_connection()
    try:
        ler(c)
    except Exception as e:
        erros += 1
        print(f'  (erro esperado: {e!r})')
    finally:
        D.release(c)
checar(erros <= 1, f'usada há pouco: no máximo um erro, e a morta não volta ({erros} em 3)')

c = D.get_connection()
numero = pid(c)
D.release(c)
if D._pool and isinstance(D._pool[-1], tuple):
    D._pool[-1] = (D._pool[-1][0], time.time() - 3600)      # parada há 1 h
derrubar(numero)
c = D.get_connection()
try:
    ler(c)
    bom = pid(c) != numero
except Exception as e:
    bom = repr(e)
checar(bom is True, f'parada há mais de 30s: é trocada antes, sem erro nenhum ({bom})')
D.release(c)

print('\n-- queda no meio de uma gravação')
c = D.get_connection()
numero = pid(c)
c.cursor().execute('INSERT INTO guild_config (key, value) VALUES (%s, %s)', (CHAVE, 'caiu antes do commit'))
derrubar(numero)
try:
    c.commit()
    levantou = False
except Exception:
    levantou = True
try:
    c.rollback()      # é o que as funções fazem no except
    desfez = True
except Exception as e:
    desfez = repr(e)
D.release(c)
c = D.get_connection()
checar(levantou and ler(c) is None, 'o commit avisa que falhou e nada fica gravado')
checar(desfez is True, f'o rollback do except não vira um segundo erro, que esconderia o primeiro ({desfez})')
D.release(c)

# Um erro no MEIO da conversa (texto que não dá para mandar, valor que o Python não
# entende) deixa uma resposta por ler. Quem seguia na mesma conexão lia a resposta do
# comando anterior: pedia "Caio" e vinha "Bia" (medido no site em 12/2026).
MEIO_EMOJI = '\ud83d'
CERTO = ['Bia', 'Caio', 'Duda', 'Edu']


def usar(sql, args=()):
    """Um pedido: pega a conexão, consulta e devolve. Volta (resultado, conexão)."""
    c = D.get_connection()
    try:
        k = c.cursor()
        k.execute(sql, args)
        return k.fetchone()[0], c
    except Exception as e:
        return f'{type(e).__name__}: {str(e)[:60]}', c
    finally:
        D.release(c)


def proximos():
    """O que os quatro pedidos seguintes recebem."""
    return [usar('SELECT %s::text', (nome,))[0] for nome in CERTO]


print('\n-- erro no meio da conversa com o banco')
deu, _ = usar('SELECT %s::text', (MEIO_EMOJI,))
checar(deu.startswith('UnicodeEncodeError'), f'preparo: meio emoji não dá para gravar ({deu})')
veio = proximos()
checar(veio == CERTO, f'os quatro pedidos seguintes recebem o que pediram ({veio})')
deu, _ = usar("SELECT '24:00:00'::time")
checar(str(deu).startswith('ValueError'), f'preparo: hora que o Python não entende para a leitura no meio ({deu})')
veio = proximos()
checar(veio == CERTO, f'os quatro pedidos seguintes recebem o que pediram ({veio})')

_, antes = usar('SELECT %s::text', ('Ana',))
deu, usada = usar('SELECT * FROM tabela_que_nao_existe')
veio, depois = usar('SELECT %s::text', ('Ana',))
checar(str(deu).startswith('DatabaseError') and antes is usada is depois and veio == 'Ana',
       f'recusa do servidor não gasta a conexão ({deu})')

print('\n-- quem segue na mesma conexão depois do erro')
c = D.get_connection()
k = c.cursor()
try:
    k.execute("SELECT '24:00:00'::time")
except ValueError:
    pass
try:
    c.rollback()      # é o que as funções fazem no except: não pode virar outro erro
    desfez = True
except Exception as e:
    desfez = repr(e)
try:
    k.execute('SELECT %s::text', ('Bia',))
    leu = k.fetchone()
except Exception as e:
    leu = type(e).__name__
D.release(c)
checar(desfez is True, f'o rollback do except passa ({desfez})')
checar(leu in (['Bia'], 'InterfaceError'), f'a leitura seguinte dá certo ou avisa, nunca vem trocada ({leu})')

c = D.get_connection()
k = c.cursor()
k.execute('CREATE TABLE t_pool (nome text)')
c.commit()
gravar = 'INSERT INTO t_pool (nome) VALUES (%s)'
try:
    k.execute(gravar, (MEIO_EMOJI,))
except UnicodeEncodeError:
    pass
try:
    c.rollback()
except Exception as e:
    print(f'  (o rollback deu erro: {e!r})')
try:
    k.execute(gravar, ('Ana',))
    c.commit()
    disse = 1
except Exception:
    disse = 0
D.release(c)
tem, _ = usar('SELECT count(*) FROM t_pool')
checar(disse == tem, f'o que a função entendeu é o que está no banco (entendeu {disse}, tem {tem})')
c = D.get_connection()
c.cursor().execute('DROP TABLE t_pool')
c.commit()
D.release(c)

# O /quem_e lê sete tabelas, uma por vez. Um erro na primeira fazia todas as outras
# falharem, e o comando afirmava "Nenhum registro no banco" de quem tem registro.
print('\n-- /quem_e com erro no meio da busca')
QUEM = '900000000000000001'


def rodar(*comandos):
    c = D.get_connection()
    for sql in comandos:
        c.cursor().execute(sql)
    c.commit()
    D.release(c)


rodar(f"INSERT INTO tickets (channel_id, discord_id, username, ticket_type) "
      f"VALUES ('teste_pool', '{QUEM}', 'Fulano', 'recrutamento')",
      'ALTER TABLE players RENAME TO players_fora')
achou = D.rastrear_discord_id(QUEM)
ninguem = D.rastrear_discord_id('900000000000000002')
rodar('ALTER TABLE players_fora RENAME TO players')
checar(achou is not None and achou['nomes'] == ['Fulano'],
       f'uma tabela com problema: as outras são lidas ({achou})')
checar(ninguem is None, f'nada achado e uma tabela sem ler: não afirma que não há registro ({ninguem})')
ninguem = D.rastrear_discord_id('900000000000000002')
checar(ninguem is not None and not ninguem['fontes'], f'tudo lido e nada achado: aí sim, nenhum registro ({ninguem})')

rodar(f"INSERT INTO players (discord_id, username) VALUES ('{QUEM}', 'Fulano')")
pegar, consultar = D.get_connection, D._Conexao.execute_unnamed


def pegar_anotando():
    global numero
    c = pegar()
    numero = pid(c)
    return c


def cair_na_segunda(self, sql, *a, **k):
    if 'FROM transactions' in sql:
        derrubar(numero)
    return consultar(self, sql, *a, **k)


D.get_connection, D._Conexao.execute_unnamed = pegar_anotando, cair_na_segunda
achou = D.rastrear_discord_id(QUEM)
D.get_connection, D._Conexao.execute_unnamed = pegar, consultar
checar(achou is None, f'a conexão caiu depois da primeira: diz que não leu, e não mostra só o começo ({achou})')
rodar("DELETE FROM tickets WHERE channel_id='teste_pool'", f"DELETE FROM players WHERE discord_id='{QUEM}'")

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: conexões guardadas não vazam gravação nem devolvem conexão morta')
