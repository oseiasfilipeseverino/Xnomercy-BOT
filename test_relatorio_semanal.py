"""Relatório semanal: dado que falha aparece como falha, não como zero.

Em 20/09 o log mostrou:

    [weekly_report] Erro ao coletar stats: operator does not exist:
    text > timestamp with time zone

As colunas de data do banco são TEXT (DEFAULT CURRENT_TIMESTAMP), e a consulta
comparava texto com data. Tudo rodava num try só: a primeira consulta com data
derrubava as outras, e o relatório de domingo saiu com "0 eventos, 0 splits,
0 transações, 0 prata movimentada". Rodando as consultas novas no banco de
produção (só leitura) em 24/09, havia dezenas de eventos, splits, transações e
prata movimentada na semana — tudo isso tinha virado zero. Nomes e valores daqui
são inventados.

Uso:  python test_relatorio_semanal.py
"""
import asyncio
import datetime
import pathlib
import re
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import database
import weekly_report as wr

cog = wr.WeeklyReportCog.__new__(wr.WeeklyReportCog)

print('\n-- toda comparação de data converte o TEXT antes')
for nome, sql in cog._consultas():
    for col in ('created_at', 'assigned_at'):
        if re.search(rf'\b{col}\b\s*>', sql):
            checar(False, f'{nome}: compara {col} (TEXT) direto com data')
    if 'INTERVAL' in sql:
        checar('::timestamptz' in sql and 'CASE WHEN' in sql,
               f'{nome}: converte com CASE (só o que tem cara de data)')


class Cursor:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=None):
        self.conn.feitas.append(sql)
        if self.conn.quebra and self.conn.quebra in sql:
            self.conn.abortada = True
            raise RuntimeError('simulada')
        if self.conn.abortada:
            raise RuntimeError('current transaction is aborted')
        self._sql = sql

    def fetchall(self):
        s = self._sql
        if 'SUM(balance)' in s:
            return [(80, 123456789.6)]
        if 'username, balance' in s:
            return [('TROVOADA', 900000.0)]
        if "status = 'split_done'" in s:
            return [(11,)]
        if 'FROM scheduled_events' in s:
            return [(54,)]
        if 'slot_assignments' in s:
            return [('Ventoz', 25)]
        if 'energy_records' in s:
            return [('Invencivel10', -248)]
        if 'FROM transactions' in s:
            return [(135, 200000000.0)]
        return []


class Conn:
    def __init__(self, quebra=None):
        self.quebra = quebra
        self.feitas = []
        self.abortada = False

    def cursor(self):
        return Cursor(self)

    def rollback(self):
        self.abortada = False


def coletar(quebra=None):
    conn = Conn(quebra)
    orig = (database.get_connection, database.release)
    database.get_connection, database.release = (lambda: conn), (lambda c: None)
    try:
        return cog._get_stats()
    finally:
        database.get_connection, database.release = orig


print('\n-- tudo funcionando')
st = coletar()
checar(st['events_week'] == 54 and st['splits_week'] == 11, 'eventos e splits da semana')
checar(st['transactions_week'] == 135 and st['silver_moved'] == 200000000.0, 'transações e prata movimentada')

print('\n-- uma consulta falha, as outras continuam')
st = coletar(quebra='FROM slot_assignments')
checar(st['top_participants'] is None, 'a que falhou fica None (não [], que vira "nenhum evento")')
checar(st['transactions_week'] == 135 and st['events_week'] == 54,
       'as depois dela não se perdem (rollback da transação abortada)')
emb = cog._build_report(st)
campos = {f.name: f.value for f in emb.fields}
checar(campos.get('Top Participação') == 'indisponível', 'o relatório diz "indisponível", não "Nenhum evento"')
checar('**54**' in campos.get('Eventos', ''), 'e mostra os eventos que deram certo')

st = coletar(quebra='FROM transactions')
emb = cog._build_report(st)
fin = {f.name: f.value for f in emb.fields}.get('Financeiro', '')
checar('Transações: **indisponível**' in fin and 'Prata movimentada: **indisponível**' in fin,
       'transações que falham: "indisponível", nunca 0')

print('\n-- a conexão cai no meio da coleta')


class ConnQueCai(Conn):
    """Perde a rede na consulta com `onde`; dali em diante recusa tudo, como a _Conexao."""
    _morta = False

    def __init__(self, onde):
        super().__init__()
        self.onde = onde

    def cursor(self):
        cur = super().cursor()
        consultar = cur.execute

        def execute(sql, params=None):
            if self._morta:
                raise RuntimeError('esta conexão não serve mais')
            if self.onde in sql:
                self._morta = True
                raise OSError('a rede caiu')
            consultar(sql, params)
        cur.execute = execute
        return cur


class Domingo(datetime.datetime):
    @classmethod
    def utcnow(cls):
        return cls(2026, 12, 20, 23, 30)      # domingo, 20h30 em Brasília


class Canal:
    def __init__(self):
        self.enviados = []

    async def send(self, **kw):
        self.enviados.append(kw['embed'])


async def run_db(fn, *a, **kw):
    return fn(*a, **kw)


canal, config = Canal(), {'weekly_report_last_sent': '', 'channel_logs': '77'}
cog._get_guild = lambda: types.SimpleNamespace(get_channel=lambda i: canal)
orig = (database.run_db, database.get_config, database.set_config, database.get_connection, database.release)
database.run_db, database.get_config = run_db, lambda k, *a: config.get(k, '')
database.set_config, database.release = config.__setitem__, lambda c: None
wr.datetime = types.SimpleNamespace(datetime=Domingo, timedelta=datetime.timedelta)
uma_volta = lambda: asyncio.run(wr.WeeklyReportCog.weekly_report_task.coro(cog))

database.get_connection = lambda: ConnQueCai('SELECT username, balance')
uma_volta()
checar(not canal.enviados and not config['weekly_report_last_sent'],
       f'não posta um relatório quase todo "indisponível" nem dá a semana por enviada '
       f'({len(canal.enviados)}, {config["weekly_report_last_sent"]!r})')
database.get_connection = lambda: Conn()
uma_volta()
campos = {f.name: f.value for f in canal.enviados[-1].fields} if canal.enviados else {}
checar(len(canal.enviados) == 1 and '**54**' in campos.get('Eventos', '')
       and config['weekly_report_last_sent'] == '2026-12-20',
       f'na volta seguinte, com o banco de pé, sai inteiro ({len(canal.enviados)} enviado(s))')

print('\n-- o bot estava fora no domingo à noite (V3-12)')


def em(*quando):
    """Uma volta no horário dado (UTC). Devolve quantos relatórios saíram nela."""
    class Quando(datetime.datetime):
        @classmethod
        def utcnow(cls):
            return cls(*quando)
    wr.datetime = types.SimpleNamespace(datetime=Quando, timedelta=datetime.timedelta)
    antes = len(canal.enviados)
    uma_volta()
    return len(canal.enviados) - antes


ultimo = lambda: config['weekly_report_last_sent']
checar(em(2026, 12, 27, 22) == 0, 'domingo às 19h: ainda não')
checar(em(2026, 12, 28, 11) == 1 and ultimo() == '2026-12-27', f'segunda às 8h: manda o de domingo ({ultimo()})')
checar(em(2026, 12, 28, 12) == 0, 'e uma vez só')
checar(em(2027, 1, 3, 23) == 1 and ultimo() == '2027-01-03', f'no domingo seguinte, sai às 20h como sempre ({ultimo()})')
checar(em(2027, 1, 13, 12) == 0 and ultimo() == '2027-01-03', 'quarta-feira: velho demais, espera o próximo domingo')

wr.datetime = datetime
(database.run_db, database.get_config, database.set_config, database.get_connection, database.release) = orig

print('\n-- afericao')
checar(wr._ou_indisp(0) == '0' and wr._ou_indisp(None) == 'indisponível',
       'zero de verdade continua aparecendo como 0')

if falhas:
    print(f'\nFALHOU: {len(falhas)}\n')
    for f in falhas:
        print(f'  - {f}')
    sys.exit(1)
print('\nOK: o relatório semanal não inventa zero')
