"""Conexões guardadas do bot: só testa a que ficou parada, e não guarda a que morreu.

PERF-08 (revisão de dezembro): cada uso de uma conexão começava com um SELECT 1, o que
dobrava as idas ao banco. A regra agora é a do site: só testa a que ficou parada há
mais de 30s. Ela só é segura junto com a outra metade: a conexão que perdeu a rede no
meio de um comando não volta a ser guardada.

Sem banco. A parte com Postgres de verdade está em test_pool_real.py.
Uso:  python test_pool.py
"""
import pathlib
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import database as D


class Conexao:
    """Conexão de mentira. `lenta` segura a ida ao banco até o teste soltar."""

    def __init__(self, nome, lenta=None, quebrada=False):
        self.nome, self.lenta, self.quebrada = nome, lenta, quebrada
        self._in_transaction, self.fechada, self.idas = False, False, []
        self.chegou = threading.Event()

    def _rede(self, sql):
        self.idas.append(sql)
        self.chegou.set()
        if self.lenta:
            self.lenta.wait(5)
        if self.quebrada:
            raise OSError('conexão caiu')

    def cursor(self):
        return self

    def execute(self, sql, *a):
        self._rede(sql)
        self._in_transaction = True

    def execute_simple(self, sql):
        self._rede(sql)
        self._in_transaction = False

    def rollback(self):
        if self._in_transaction:
            self.execute_simple('ROLLBACK')

    def close(self):
        self.fechada = True


novas = []
D.pg8000.dbapi.connect = lambda **k: novas.append(Conexao(f'nova{len(novas) + 1}')) or novas[-1]
D.DATABASE_URL = 'postgresql://u:s@localhost:5432/x'
relogio = [1000.0]
hora_certa, time.time = time.time, lambda: relogio[0]


def em_linha(f, *a):
    """Roda f noutra thread; devolve (thread, lista com o resultado)."""
    r = []
    t = threading.Thread(target=lambda: r.append(f(*a)), daemon=True)
    t.start()
    return t, r


print('\n-- testa só a que ficou parada')
c1 = D.get_connection()
c1.execute('SELECT x')
D.release(c1)
relogio[0] += 5
c2 = D.get_connection()
checar(c2 is c1 and 'SELECT 1' not in c1.idas, f'devolvida há 5s: volta sem teste ({c1.idas})')
checar(c1.idas == ['SELECT x', 'ROLLBACK'], f'a volta ao pool desfaz o que ficou aberto, em 1 ida ({c1.idas})')
D.release(c2)
relogio[0] += 120
c3 = D.get_connection()
checar(c3 is c1 and c1.idas.count('SELECT 1') == 1, f'parada há 2 min: testa uma vez antes de usar ({c1.idas})')
D.release(c3)
c1.quebrada = True
relogio[0] += 120
c4 = D.get_connection()
checar(c4 is not c1 and c1.fechada and len(novas) == 2, 'parada e morta: fecha e abre outra, sem erro para quem pediu')
D.release(c4)

print('\n-- a que morreu no meio de um comando não é guardada')
D._pool.clear()
morta = Conexao('morta')
morta._morta = True
D.release(morta)
checar(morta.fechada and not D._pool, 'marcada como morta: fecha')
suja = Conexao('suja', quebrada=True)
suja._in_transaction = True
D.release(suja)
checar(suja.fechada and not D._pool, 'não conseguiu desfazer: fecha')

print('\n-- uma conexão lenta não prende as outras')
solta = threading.Event()
lenta, outra = Conexao('lenta', lenta=solta), Conexao('outra')
lenta._in_transaction = True
t1, _ = em_linha(D.release, lenta)
lenta.chegou.wait(3)
t2, _ = em_linha(D.release, outra)
t2.join(1)
devolveu = not t2.is_alive()
t3, pegou = em_linha(D.get_connection)
t3.join(1)
checar(devolveu and pegou == [outra], f'enquanto uma espera o banco para desfazer, as outras entram e saem ({devolveu}, {len(pegou)})')
solta.set()
for t in (t1, t2, t3):
    t.join(3)

print('\n-- o teto continua')
D._pool.clear()
varias = [Conexao(str(i)) for i in range(D._MAX_POOL + 3)]
for x in varias:
    D.release(x)
checar(len(D._pool) == D._MAX_POOL and sum(x.fechada for x in varias) == 3, 'acima do teto, fecha em vez de guardar')
D.release(None)

time.time = hora_certa
if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: só testa a conexão que ficou parada')
