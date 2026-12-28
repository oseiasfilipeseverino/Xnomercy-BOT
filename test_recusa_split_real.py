"""Split do site recusado: quem recusa diz o motivo, e quem enviou fica sabendo (28/12/2026, V3-28).

Até ali a recusa não pedia motivo e só ia para o canal de logs. Das 10 recusas desde julho, nenhuma
foi refeita no mesmo evento.
De verdade: o banco, o botão, o formulário e a tarefa que avisa. De mentira: o Discord.
Uso:  python testes_banco.py test_recusa_split_real.py
"""
import asyncio
import json
import os
import pathlib
import sys
import types

if not os.environ.get('XNM_BANCO_DESCARTAVEL'):
    print('  (fora da testes_banco.py: pulado)')
    sys.exit(0)

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import discord
import database
import site_splits

conn = database.get_connection()
conn.autocommit = True
k = conn.cursor()


def sql(q, a=()):
    k.execute(q, a)
    return k.fetchall() if k.description else None


def ler(texto=None, embed=None):
    return ' '.join([texto or ''] + ([embed.title or '', embed.description or ''] + [f'{f.name} {f.value}' for f in embed.fields] if embed else []))


class Canal:
    def __init__(self):
        self.ditas = []

    async def send(self, texto=None, embed=None, **kw):
        self.ditas.append(ler(texto, embed))
        return types.SimpleNamespace(id=900)


class Membro:
    """A Ana, que fez o split. `erro`: o que o Discord responde quando o bot manda a DM."""
    def __init__(self):
        self.id, self.display_name, self.dms, self.erro = 55, 'Ana', [], None

    async def send(self, texto=None, embed=None, **kw):
        if self.erro:
            raise self.erro
        self.dms.append(ler(texto, embed))


ana, logs, financeiro = Membro(), Canal(), Canal()
guilda = types.SimpleNamespace(id=1, get_member=lambda i: ana if i == ana.id else None, get_channel=lambda i: {1: logs, 2: financeiro}.get(i))
bot = types.SimpleNamespace(guilds=[guilda])
site_splits.tasks.Loop.start = lambda *a, **kw: None
cog = site_splits.SiteSplitsCog(bot)
for chave, valor in (('channel_logs', '1'), ('channel_financeiro', '2')):
    sql('INSERT INTO guild_config(key, value) VALUES(%s, %s) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value', (chave, valor))
sql('DELETE FROM pending_splits')      # no GitHub a lista inteira usa o mesmo banco, e outro teste deixa um esperando


class Clique:
    """Um clique em Recusar, ou o envio do formulário, na mensagem do split."""
    def __init__(self, mensagem, lider=True):
        self.user = types.SimpleNamespace(id=7, display_name='Bia', lider=lider)
        self.guild, self.message, self.response, self.followup = guilda, mensagem, self, types.SimpleNamespace(send=self.dizer)
        self.ditas, self.formulario = [], None

    async def dizer(self, texto=None, ephemeral=False, **kw):
        self.ditas.append((texto, ephemeral))

    send_message = dizer

    async def send_modal(self, modal):
        self.formulario = modal

    async def defer(self, **kw):
        pass


class Mensagem:
    def __init__(self):
        self.embeds, self.botoes = [discord.Embed(title='⏳ Split Pendente (via site) — CTA')], True

    async def edit(self, embed=None, view=None, **kw):
        self.embeds, self.botoes = [embed], any(not b.disabled for b in view.children)


site_splits.is_financial = lambda u: u.lider
VAGAS = json.dumps([{'name': 'Tank'}])


def novo(quem='55', postado=True):
    """Um evento encerrado com split esperando aprovação. Devolve (evento, split)."""
    ev = sql("INSERT INTO scheduled_events(title, channel_id, slots, scheduled_time, status, created_by) "
             "VALUES('CTA', '3', %s, '2026-12-27T20:00', 'pending_split', 'ana') RETURNING id", (VAGAS,))[0][0]
    return ev, sql("INSERT INTO pending_splits(event_id, total_loot, participants_json, submitted_by, enviado_por_id, discord_message_id) "
                   "VALUES(%s, 1500000, '[]', 'Ana', %s, %s) RETURNING id", (ev, quem, '9' if postado else ''))[0][0]


def estado(ev, sid):
    return sql('SELECT p.status, p.reviewed_by, p.motivo_recusa, e.status FROM pending_splits p JOIN scheduled_events e ON e.id=p.event_id WHERE p.id=%s',
               (sid,))[0]


async def recusar(sid, motivo, durante=None, lider=True):
    """Clica em Recusar e envia o formulário. `durante` roda com o formulário aberto."""
    painel, m = site_splits.SitePendingSplitView(sid), Mensagem()
    clique = Clique(m, lider)
    await next(b for b in painel.children if 'Recusar' in b.label).callback(clique)
    if not clique.formulario:
        return clique, m
    if durante:
        durante()
    envio = Clique(m, lider)
    clique.formulario.motivo._value = motivo
    await clique.formulario.on_submit(envio)
    envio.formulario = clique.formulario
    return envio, m


def volta():
    """Uma volta da tarefa de 20 segundos."""
    asyncio.run(cog.post_pending_splits.coro(cog))


print('\n-- o clique em Recusar')
ev, sid = novo()
it, m = asyncio.run(recusar(sid, 'x', lider=False))
checar(not it.formulario and it.ditas and it.ditas[0][1] and estado(ev, sid)[0] == 'pending', f'quem não aprova pagamento não vê o formulário ({it.ditas})')
aberto = []
it, m = asyncio.run(recusar(sid, 'Faltou o reparo', durante=lambda: aberto.append(estado(ev, sid)[0])))
checar(it.formulario and it.formulario.motivo.required and it.formulario.motivo.max_length == 300, 'abre um formulário que exige o motivo')
checar(aberto == ['pending'], f'abrir o formulário ainda não recusa ({aberto})')
checar(estado(ev, sid) == ['rejected', 'Bia', 'Faltou o reparo', 'finished'], f'enviar recusa, guarda quem e por quê, e devolve o evento ({estado(ev, sid)})')
lido = ler(embed=m.embeds[0])
checar('Recusado' in lido and 'CTA' in lido and 'Faltou o reparo' in lido and not m.botoes, f'a mensagem do financeiro mostra o motivo e fica sem botões ({lido!r})')
checar(len(logs.ditas) == 1 and all(t in logs.ditas[0] for t in ('Bia', 'recusou', 'CTA', 'Faltou o reparo', 'Ana')), f'o canal de logs também ({logs.ditas})')
checar(it.ditas and it.ditas[-1][1] and 'recusado' in it.ditas[-1][0].lower(), f'e quem recusou recebe a resposta ({it.ditas})')

print('\n-- quem enviou recebe uma DM')
volta()
checar(len(ana.dms) == 1 and all(t in ana.dms[0] for t in ('CTA', 'Bia', 'Faltou o reparo', f'https://xnomercy.com/eventos/finalizar/{ev}')),
       f'com o evento, quem recusou, o motivo e o link para corrigir ({ana.dms})')
volta()
checar(len(ana.dms) == 1 and len(logs.ditas) == 1, f'uma vez só ({len(ana.dms)})')

ev, sid = novo()
sql("UPDATE pending_splits SET status='rejected' WHERE id=%s", (sid,))
volta()
checar(len(ana.dms) == 1 and len(logs.ditas) == 1, 'recusa de antes de 28/12: ninguém é avisado agora')

print('\n-- já resolvido por outra pessoa')
ev, sid = novo()
it, m = asyncio.run(recusar(sid, 'atrasei', durante=lambda: database.approve_pending_split(sid, 'Caio')))
checar(estado(ev, sid)[:3] == ['approved', 'Caio', ''] and 'já resolveu' in it.ditas[-1][0], f'aprovado com o formulário aberto: continua aprovado ({estado(ev, sid)}, {it.ditas})')
volta()
checar(len(ana.dms) == 1, 'e ninguém é avisado de uma recusa que não aconteceu')
ev, sid = novo()
it, m = asyncio.run(recusar(sid, '   '))
checar(estado(ev, sid)[0] == 'pending' and 'motivo' in it.ditas[-1][0], f'motivo só com espaço: pede de novo ({it.ditas})')

print('\n-- a DM não sai')
resposta = lambda s: types.SimpleNamespace(status=s, reason='x')
antes = len(logs.ditas)
database.reject_pending_split(sid, 'Caio', 'Valor errado')      # recusado pelo site: a mesma função
ana.erro = discord.HTTPException(resposta(503), 'fora do ar')
volta()
checar(not ana.dms[1:] and len(logs.ditas) == antes, 'Discord fora do ar: nada é dado como avisado')
ana.erro = None
volta()
checar(len(ana.dms) == 2 and 'Valor errado' in ana.dms[1] and 'Caio' in ana.dms[1], f'a DM sai quando ele volta, também na recusa feita pelo site ({ana.dms[1:]})')
ana.erro = discord.Forbidden(resposta(403), 'DM fechada')
ev, sid = novo()
database.reject_pending_split(sid, 'Caio', 'Faltou gente')
volta(), volta()
checar(len(logs.ditas) == antes + 1 and all(t in logs.ditas[-1] for t in ('Ana', 'CTA', 'Faltou gente')),
       f'DM fechada: o canal de logs pede para alguém avisar, uma vez só ({logs.ditas[antes:]})')
ana.erro = None
for quem in ('', 'login-antigo', '77'):         # split de antes de 28/12, login por senha e quem saiu do servidor
    ev, sid = novo(quem)
    database.reject_pending_split(sid, 'Caio', 'Sem DM')
    volta(), volta()
checar(len(logs.ditas) == antes + 4 and len(ana.dms) == 2, f'sem saber para quem mandar: idem ({len(logs.ditas) - antes - 1} de 3)')

print('\n-- o banco cai depois da DM')
ev, sid = novo()
database.reject_pending_split(sid, 'Caio', 'Uma vez só')
marcar = database.marcar_recusa_avisada


def marcar_recusa_avisada(*a):
    raise RuntimeError('network error')


database.marcar_recusa_avisada = marcar_recusa_avisada
volta(), volta()
database.marcar_recusa_avisada = marcar
volta()
checar(len(ana.dms) == 3, f'a DM não se repete ({len(ana.dms) - 2} DMs)')
checar(not sql('SELECT 1 FROM pending_splits WHERE avisar_recusa'), 'e a marca é gravada quando ele volta')

print('\n-- o aviso não atrapalha os splits novos')
ev, sid = novo(postado=False)
ler_recusados = database.splits_recusados_sem_aviso


def splits_recusados_sem_aviso():
    raise RuntimeError('network error')


database.splits_recusados_sem_aviso = splits_recusados_sem_aviso
volta()
database.splits_recusados_sem_aviso = ler_recusados
checar(len(financeiro.ditas) == 1 and 'CTA' in financeiro.ditas[0], f'o split novo é postado do mesmo jeito ({len(financeiro.ditas)})')

print()
if falhas:
    print(f'FALHOU: {len(falhas)}')
    sys.exit(1)
print('OK: a recusa diz o motivo e chega em quem enviou')
