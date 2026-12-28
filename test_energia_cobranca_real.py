"""Cobrança semanal de energia e fila de avisos do site (V3-30 e V3-31, revisão de 28/12).

A cobrança saía com planilha velha sem dizer até que dia a conta valia, e um reinício no
meio mandava de novo para quem já tinha recebido. A fila de avisos apagava a linha antes de
postar: com o Discord fora, o aviso sumia.
Roda as tarefas de verdade, com relógio e Discord de mentira, num Postgres descartável.
Uso:  python testes_banco.py test_energia_cobranca_real.py
"""
import asyncio
import contextlib
import datetime as dt
import io
import os
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))
if not os.environ.get('DATABASE_URL'):
    print('  (sem DATABASE_URL: pulado)')
    sys.exit(0)

import discord  # noqa: E402

import database  # noqa: E402
import energy_notifications as en  # noqa: E402

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


def sql(q, args=(), le=False):
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute(q, args)
        r = c.fetchall() if le else None
        conn.commit()
        return r
    finally:
        database.release(conn)


def config(chave, valor=None):
    if valor is not None:
        en._gravar_site_config(chave, valor)
    r = sql('SELECT value FROM site_config WHERE key=%s', (chave,), True)
    return r[0][0] if r else ''


SEGUNDA = dt.datetime(2026, 12, 28, 15, 5)          # 12h05 em Brasília
AGORA = [SEGUNDA]


class Relogio(dt.datetime):
    @classmethod
    def utcnow(cls):
        return AGORA[0]


en.datetime = types.SimpleNamespace(datetime=Relogio, timedelta=dt.timedelta, timezone=dt.timezone)


class Pessoa:
    bot, roles = False, []

    def __init__(self, nome, fecha=False):
        self.name, self.nick, self.display_name = 'conta_' + nome, '[NM] ' + nome, '[NM] ' + nome
        self.fecha = fecha

    async def send(self, texto, **kw):
        if self.fecha:
            raise discord.Forbidden(types.SimpleNamespace(status=403, reason=''), 'DM fechada')
        if d.morre_em == len(d.dms):
            raise KeyboardInterrupt('o bot reiniciou no meio')
        d.dms.append((self.nick.split()[-1], texto))


class Canal:
    async def send(self, texto=None, embed=None, **kw):
        if d.erro:
            raise d.erro
        if texto == d.recusa:
            raise discord.HTTPException(types.SimpleNamespace(status=400, reason='Bad Request'), 'texto longo demais')
        if not (texto or '').startswith('⚠️ **[energy_notifications]**'):      # o aviso de que a tarefa falhou
            d.canal.append(texto or f'{embed.title}\n{embed.description}')


class Mundo:
    def __init__(self):
        self.dms, self.canal, self.morre_em, self.erro, self.recusa = [], [], None, None, ''


d = Mundo()
NOMES = ['Ana', 'Bia', 'Caio', 'Davi']
guild = types.SimpleNamespace(members=[Pessoa(n) for n in NOMES], get_channel=lambda i: Canal())
avisos = []


async def alerta(guild, titulo, detalhe, *a, **kw):
    avisos.append(f'{titulo}: {detalhe}')

en.alertar_financeiro = alerta


def novo_cog():
    """Um bot que acabou de ligar."""
    en.EnergyNotifications._backoff_until, en.EnergyNotifications._consecutive_failures = {}, {}
    en.EnergyNotifications._alerted_errors = set()
    c = en.EnergyNotifications.__new__(en.EnergyNotifications)
    c._get_guild = lambda: guild
    return c


def volta(cog=None, quando=None, tarefa='weekly_check'):
    """Uma volta da tarefa. Devolve o que foi por DM nela."""
    global d
    if quando:
        AGORA[0] = quando
    antes, log = len(d.dms), io.StringIO()
    with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        try:
            asyncio.run(getattr(en.EnergyNotifications, tarefa).coro(cog or novo_cog()))
        except KeyboardInterrupt:
            pass
    volta.log = log.getvalue()
    return d.dms[antes:]


def zerar(planilha='2026-12-27 21:30:00'):
    global d
    d = Mundo()
    avisos.clear()
    AGORA[0] = SEGUNDA
    sql('DELETE FROM energy_records')
    sql("DELETE FROM site_config WHERE key LIKE 'energy_%%'")
    sql("INSERT INTO guild_config (key, value) VALUES ('channel_logs', '5') ON CONFLICT (key) DO UPDATE SET value='5'")
    config('energy_weekly_enabled', '1')
    for i, n in enumerate(NOMES):
        sql('INSERT INTO energy_records (recorded_at, player, reason, amount) VALUES (%s, %s, %s, %s)',
            (planilha, n, 'Retirada', -100 * (i + 1)))


print('\n-- a cobrança diz até que dia a conta vale')
zerar()
foi = volta()
checar(sorted(n for n, _ in foi) == NOMES, f'planilha de ontem: cobra os quatro ({len(foi)})')
checar(all('27/12' in t and '18h30' in t for _, t in foi), f'e diz até quando, no horário de Brasília ({foi[0][1] if foi else ""!r})')
checar(config('energy_weekly_last_sent') == '2026-12-28' and volta() == [], 'uma vez por semana')

print('\n-- planilha velha: espera a nova, e avisa a liderança uma vez')
zerar(planilha='2026-12-20 22:05:00')
foi = volta()
checar(foi == [], f'planilha de 8 dias: não cobra ninguém ({len(foi)})')
checar(len(avisos) == 1 and '20/12' in avisos[0], f'avisa a liderança, com o dia da planilha ({avisos})')
volta(), volta(quando=SEGUNDA + dt.timedelta(hours=5))
checar(len(avisos) == 1, f'uma vez só, mesmo reiniciando ({len(avisos)})')
sql("INSERT INTO energy_records (recorded_at, player, reason, amount) VALUES ('2026-12-28 21:00:00', 'Ana', 'Quitado na mão por Bia', 40)")
checar(volta(quando=SEGUNDA + dt.timedelta(hours=7)) == [], 'quitar alguém na mão não faz a planilha parecer nova')
sql("INSERT INTO energy_records (recorded_at, player, reason, amount) VALUES ('2026-12-28 22:00:00', 'Ana', 'Depósito', 10)")
foi = volta(quando=SEGUNDA + dt.timedelta(hours=8))
checar(len(foi) == 4 and all('28/12' in t for _, t in foi), f'a planilha nova entrou: cobra sozinho na volta seguinte ({len(foi)})')
checar(dict(foi).get('Ana', '').count('50 energia') == 1, f'com a conta nova ({dict(foi).get("Ana")!r})')

print('\n-- ninguém recebe duas vezes')
zerar()
d.morre_em = 2
volta()
d.morre_em = None
checar(len(d.dms) == 2, f'o bot reiniciou depois da 2ª DM ({len(d.dms)})')
volta(), volta()
nomes = [n for n, _ in d.dms]
checar(len(nomes) == len(set(nomes)) and len(nomes) >= 3, f'continua de onde parou, sem repetir ({nomes})')
zerar()
gravar = en._gravar_site_config


def so_falha_no_fim(chave, valor):
    if chave == 'energy_weekly_last_sent':
        raise RuntimeError('banco fora')
    gravar(chave, valor)

en._gravar_site_config = so_falha_no_fim
volta()
en._gravar_site_config = gravar
volta()
nomes = [n for n, _ in d.dms]
checar(sorted(nomes) == NOMES, f'banco falhou só ao anotar "enviado": ninguém recebe de novo ({nomes})')
zerar()
guild.members[1].fecha = True
volta()
checar(sorted(n for n, _ in d.dms) == ['Ana', 'Caio', 'Davi'] and config('energy_weekly_last_sent') == '2026-12-28',
       'DM fechada não segura as outras')
guild.members[1].fecha = False
AGORA[0] = SEGUNDA + dt.timedelta(days=7)
sql("UPDATE energy_records SET recorded_at='2027-01-03 21:00:00' WHERE player='Ana'")
antes = len(d.dms)
volta()
checar(len(d.dms) - antes == 4, f'na semana seguinte, cobra todo mundo de novo ({len(d.dms) - antes})')

print('\n-- aviso do site para o canal de logs')
sql('CREATE TABLE IF NOT EXISTS pending_logs (id SERIAL PRIMARY KEY, message TEXT NOT NULL, created_at TIMESTAMP DEFAULT NOW())')
sql('DELETE FROM pending_logs')
fila = lambda: [r[0] for r in sql('SELECT message FROM pending_logs ORDER BY id', le=True)]


def por(*textos):
    for t in textos:
        sql('INSERT INTO pending_logs (message) VALUES (%s)', (t,))


zerar()
por('Split aprovado', 'Energia zerada')
cog = novo_cog()
d.erro = RuntimeError('Discord fora')
volta(cog, tarefa='check_logs')
checar(d.canal == [] and fila() == ['Split aprovado', 'Energia zerada'], f'Discord fora: os avisos ficam na fila ({fila()})')
d.erro = None
volta(cog, tarefa='check_logs')
checar(d.canal == ['Split aprovado', 'Energia zerada'] and fila() == [], f'voltou: saem, na ordem ({d.canal}, {fila()})')

zerar()
por('Um', 'Dois')
apagar = en._apagar_log


def nao_apaga(i):
    raise RuntimeError('banco caiu depois de postar')

en._apagar_log = nao_apaga
volta(cog, tarefa='check_logs')
en._apagar_log = apagar
cog._backoff_until, cog._consecutive_failures = {}, {}
volta(cog, tarefa='check_logs')
checar(d.canal == ['Um', 'Dois'] and fila() == [], f'banco falha ao apagar: não posta duas vezes ({d.canal}, {fila()})')

zerar()
por('Texto que o Discord não aceita', 'O seguinte')
d.recusa = 'Texto que o Discord não aceita'
volta(cog, tarefa='check_logs')
checar(d.canal == ['O seguinte'] and fila() == [], f'aviso que o Discord recusa não tranca a fila ({d.canal}, {fila()})')

print()
if falhas:
    print(f'FALHOU: {len(falhas)}')
    sys.exit(1)
print('OK: cobrança e avisos não se perdem nem se repetem')