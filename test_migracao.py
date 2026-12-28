"""O init_db nao pode trancar tabela quando nao ha nada pra migrar.

Mesmo motivo do teste irmao no site, mas aqui pesa mais: o init_db do bot roda
no on_ready, e o discord.py chama on_ready DE NOVO a cada reconexao. Uma noite
com a rede oscilando trancava as tabelas varias vezes — no mesmo banco em que os
4 workers do gunicorn do site faziam o mesmo.

`ALTER TABLE ... ADD COLUMN IF NOT EXISTS` pega o lock ACCESS EXCLUSIVE ANTES de
checar se a coluna existe: um ALTER que nao faz nada ainda tranca a tabela.

Uso:  python test_migracao.py
"""
import io
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


class CursorFalso:
    def __init__(self, colunas):
        self.colunas, self.executados, self._ultimo = colunas, [], None

    def execute(self, sql, params=None):
        self.executados.append(sql)
        self._ultimo = sql

    def fetchall(self):
        if 'information_schema.columns' in (self._ultimo or ''):
            return list(self.colunas)
        return []

    def fetchone(self):
        return None


class ConexaoFalsa:
    def __init__(self, colunas):
        self.cursor_obj = CursorFalso(colunas)

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        pass

    def rollback(self):
        pass


def rodar_init(colunas, conn=None):
    import database
    conn = conn or ConexaoFalsa(colunas)
    orig_get, orig_rel = database.get_connection, database.release
    database.get_connection = lambda: conn
    database.release = lambda c: None
    try:
        database.init_db()
    finally:
        database.get_connection, database.release = orig_get, orig_rel
    return conn.cursor_obj.executados


MIGRADAS = {
    ('pending_splits', 'discord_message_id'),
    ('pending_splits', 'motivo_recusa'),
    ('pending_splits', 'enviado_por_id'),
    ('pending_splits', 'avisar_recusa'),
    ('scheduled_events', 'link_url'),
    ('events', 'recusas'),
}

print('\n-- banco ja migrado (todo boot e toda reconexao) --')
sql = rodar_init(MIGRADAS)
alters = [s for s in sql if 'ALTER TABLE' in s.upper()]
checar(not alters, f'nenhum ALTER quando as colunas ja existem (rodaram {len(alters)})')
for a in alters:
    print(f'        {a.strip()[:100]}')
checar(sum('information_schema' in s for s in sql) == 1,
       'consulta o information_schema UMA vez, sem pegar lock')

print('\n-- banco novo --')
sql_novo = rodar_init(set())
alters_novo = [s for s in sql_novo if 'ALTER TABLE' in s.upper()]
checar(len(alters_novo) == len(MIGRADAS),
       f'as {len(MIGRADAS)} colunas ainda sao criadas num banco novo '
       f'(rodaram {len(alters_novo)})')

print('\n-- afericao do detector --')
checar(len(alters_novo) > len(alters),
       'o teste distingue os dois estados (senao nao esta medindo nada)')

print('\n-- a conexao cai ao criar o indice dos tickets --')


class ConexaoQueCai(ConexaoFalsa):
    """Perde a rede no comando com `onde`; dali em diante recusa tudo, como a _Conexao."""

    def __init__(self, onde, erro, morre):
        super().__init__(MIGRADAS)
        self._morta = False
        anotar = self.cursor_obj.execute

        def execute(sql, params=None):
            if self._morta:
                raise RuntimeError('esta conexao nao serve mais')
            if onde in sql:
                self._morta = morre
                raise erro
            anotar(sql, params)
        self.cursor_obj.execute = execute


def init_com_erro(erro, morre):
    """(o que o init_db levantou ou None, o que ele escreveu no log)"""
    velho, sys.stderr = sys.stderr, io.StringIO()
    try:
        rodar_init(None, ConexaoQueCai('tickets_um_aberto_v2', erro, morre))
        subiu = None
    except Exception as e:
        subiu = e
    finally:
        log, sys.stderr = sys.stderr.getvalue(), velho
    return subiu, log


queda = OSError('a rede caiu')
subiu, log = init_com_erro(queda, morre=True)
checar(subiu is queda, f'para ali e levanta a queda, para o on_ready avisar ({subiu!r})')
checar('duplicados' not in log, 'e o log nao culpa ticket duplicado, que nao tem nada com isso')
subiu, log = init_com_erro(RuntimeError({'C': '23505', 'M': 'duplicado'}), morre=False)
checar(subiu is None and 'duplicados' in log,
       f'ticket duplicado de verdade: avisa no log e o bot sobe ({subiu!r})')

print('\n-- SCHED_KEYS x colunas adicionadas por ALTER --')
import database as _d
checar(_d.SCHED_KEYS[-1] == 'link_url',
       'link_url e a ultima de SCHED_KEYS (as queries usam SELECT *)')

if falhas:
    print(f'\nFALHOU: {len(falhas)}\n')
    for f in falhas:
        print(f'  - {f}')
    sys.exit(1)
print('\nOK: init_db nao tranca tabela a toa')
