"""Evento editado no site: a mensagem, o tópico e as inscrições acompanham (C-02, 28/12/2026).

Antes, errar a hora obrigava a apagar e criar de novo: as inscrições se perdiam e o ping saía
outra vez. O site muda o evento no banco e põe uma linha em evento_edicoes; o que está aqui é
o que o bot faz com ela.

De verdade: o banco e as tarefas do bot. De mentira: o Discord.
Uso:  python testes_banco.py test_editar_evento_real.py
"""
import asyncio
import contextlib
import io
import json
import os
import pathlib
import sys
import threading
import time
import types
from datetime import datetime, timedelta, timezone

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
import scheduled_events as se

conn = database.get_connection()
conn.autocommit = True
k = conn.cursor()


def sql(q, a=()):
    k.execute(q, a)
    return list(k.fetchall()) if k.description else None


def erro(status):
    classe = {403: discord.Forbidden, 404: discord.NotFound}.get(status, discord.HTTPException)
    return classe(types.SimpleNamespace(status=status, reason='x'), 'x')


class Discord_:
    """O que existe no Discord. `quebra`: {passo: [erros, um por vez]}."""
    def __init__(self):
        self.mensagens, self.topicos, self.avisos, self.edicoes = {}, {}, [], []
        self.logs, self.historico, self.passos, self.quebra, self._id = [], [], [], {}, 100

    def passo(self, nome):
        self.passos.append(nome)
        if self.quebra.get(nome):
            e = self.quebra[nome].pop(0)
            if e:
                raise e


class Topico(discord.Thread):
    __slots__ = ('d', 'id')

    def __init__(self, d, i):
        self.d, self.id = d, i

    @property
    def name(self):
        return self.d.topicos[self.id]

    async def send(self, texto=None, **kw):
        if texto == se.INSTRUCTIONS:
            return
        self.d.passo('aviso')
        self.d.avisos.append((texto, kw))

    async def edit(self, *, name):
        self.d.passo('renomear')
        if self.d.quebra.get('renomear trava'):
            await asyncio.sleep(30)
        self.d.topicos[self.id] = name

    async def history(self, *, limit=None, oldest_first=None, after=None):
        for m in self.d.historico:
            if after is None or m.created_at > after:
                yield m


class Mensagem:
    def __init__(self, d, i):
        self.d, self.id, self.content = d, i, d.mensagens[i][0]

    async def create_thread(self, *, name, **kw):
        self.d.topicos[self.id] = name
        return Topico(self.d, self.id)

    async def edit(self, **kw):
        self.d.passo('redesenhar')
        self.d.edicoes.append(kw)
        self.d.mensagens[self.id] = (kw.get('content', self.content), kw['embed'])


class Canal:
    def __init__(self, d):
        self.d = d

    async def send(self, content=None, *, embed=None, **kw):
        self.d._id += 1
        self.d.mensagens[self.d._id] = (content, embed)
        return Mensagem(self.d, self.d._id)

    async def fetch_message(self, i):
        return Mensagem(self.d, i)


class Bot:
    def __init__(self, d):
        self.d = d
        self.guilds = [types.SimpleNamespace(id=9, name='Servidor de teste', members=[], emojis=[],
                                             get_channel=self.get_channel, unavailable=False)]

    def get_guild(self, i):
        return self.guilds[0]

    def get_channel(self, i):
        if i == 50:
            async def send(texto, **kw):
                self.d.logs.append(texto)
            return types.SimpleNamespace(send=send)
        return Topico(self.d, i) if i in self.d.topicos else Canal(self.d) if i == 1 else None

    async def fetch_channel(self, i):
        raise erro(404)


se.tasks.Loop.start = lambda self, *a, **kw: None      # as tarefas rodam quando o teste chama
database.set_config('channel_logs', '50')
sql("UPDATE scheduled_events SET status='finished'")   # o que outro teste deixou na fila


def novo(vagas=('Maça', 'Healer', 'Arco'), status='pending_post', ping=('role', '5'), titulo='CTA'):
    return sql("INSERT INTO scheduled_events (title,description,channel_id,slots,scheduled_time,created_by,status,ping_type,ping_role_id) "
               "VALUES (%s,'','1',%s,'2099-12-29T20:00','puxador',%s,%s,%s) RETURNING id",
               (titulo, json.dumps([{'name': v} for v in vagas]), status, *ping))[0][0]


def editar(eid, aviso='✏️ **Puxador** mudou este evento.', avisar='', imagem=False, renumerou=False, **campos):
    """O que o editar_evento do site grava."""
    if 'vagas' in campos:
        campos['slots'] = json.dumps([{'name': v} for v in campos.pop('vagas')])
    for campo, valor in campos.items():
        sql(f'UPDATE scheduled_events SET {campo}=%s WHERE id=%s', (valor, eid))
    return sql('INSERT INTO evento_edicoes (event_id,aviso,avisar,imagem,renumerou) VALUES (%s,%s,%s,%s,%s) RETURNING id',
               (eid, aviso, avisar, imagem, renumerou))[0][0]


async def voltas(cog, n=1, quais=('post_pending_task', 'reopen_pending_task', 'delete_pending_task', 'edit_pending_task')):
    for _ in range(n):
        for t in quais:
            await getattr(se.ScheduledEventsCog, t).coro(cog)


def rodar(cenario):
    """Cada cenário num Discord novo. Devolve o Discord, o que o cenário devolveu e o log do bot."""
    d, saida = Discord_(), io.StringIO()
    with contextlib.redirect_stdout(saida), contextlib.redirect_stderr(saida):
        r = asyncio.run(cenario(d, se.ScheduledEventsCog(Bot(d))))
    return d, r, saida.getvalue()


def quem_pinga(kw):
    m = kw['allowed_mentions']
    return m.everyone or m.roles or [u.id for u in m.users or []]


def no_ar(d):
    """A mensagem do evento no canal: (primeira linha, painel)."""
    return next(iter(d.mensagens.values()))


print('\n-- título e hora novos')


async def titulo_e_hora(d, cog):
    eid = novo()
    await voltas(cog)
    antes = no_ar(d)[0]
    editar(eid, title='CTA NOVA', scheduled_time='2099-12-30T21:00', avisar='111,222', aviso='✏️ **Puxador** mudou.\n<@111> <@222>: a hora mudou.')
    await voltas(cog, 4)
    return antes
d, antes, log = rodar(titulo_e_hora)
linha, painel = no_ar(d)
checar(antes == '<@&5> CTA -- 29/12/2099 às 20:00 BRT', f'como o evento saiu ({antes!r})')
checar(linha == '<@&5> CTA NOVA -- 30/12/2099 às 21:00 BRT', f'a primeira linha muda, e o ping continua nela ({linha!r})')
checar(painel.title == 'Evento: CTA NOVA' and painel.fields[0].value == '30/12/2099 às 21:00 BRT', f'o painel também ({painel.title!r}, {painel.fields[0].value!r})')
checar([m for _, m in d.topicos.items()] == ['CTA NOVA -- Inscrições'], f'o tópico muda de nome ({d.topicos})')
checar([t for t, _ in d.avisos] == ['✏️ **Puxador** mudou.\n<@111> <@222>: a hora mudou.'], f'e recebe um aviso só, em 4 voltas ({d.avisos})')
checar(d.avisos and quem_pinga(d.avisos[0][1]) == [111, 222], 'que avisa quem está inscrito, e só eles')
checar(d.passos.count('renomear') == 1 and d.passos.index('aviso') < d.passos.index('renomear'),
       f'aviso antes do nome: tópico parado há um dia está arquivado, e só mensagem o reabre ({d.passos})')

print('\n-- mudanças que não mexem na primeira linha')


async def so_descricao(d, cog):
    eid = novo()
    await voltas(cog)
    editar(eid, description='Tragam poção')
    await voltas(cog, 2)
d, _, log = rodar(so_descricao)
checar(len(d.edicoes) == 1 and 'content' not in d.edicoes[0] and 'Tragam poção' in no_ar(d)[1].description, f'só o painel é editado ({d.edicoes})')
checar(d.passos.count('renomear') == 0 and quem_pinga(d.avisos[0][1]) == [], 'o tópico não muda de nome, e ninguém é pingado')


async def titulo_com_mencao(d, cog):
    eid = novo(ping=('none', ''))
    await voltas(cog)
    editar(eid, title='@everyone CTA')
    await voltas(cog)
d, _, log = rodar(titulo_com_mencao)
checar(no_ar(d)[0] == '@\u200beveryone CTA -- 29/12/2099 às 20:00 BRT' and d.edicoes[0]['allowed_mentions'].everyone is False,
       f'menção escrita no título não vira ping ({no_ar(d)[0]!r})')


async def everyone(d, cog):
    eid = novo(ping=('everyone', ''))
    await voltas(cog)
    editar(eid, title='Outra')
    await voltas(cog)
d, _, log = rodar(everyone)
checar(no_ar(d)[0].startswith('@everyone Outra -- '), f'evento com @everyone: ele continua na linha ({no_ar(d)[0]!r})')

print('\n-- imagem da composição')


async def imagem(d, cog):
    eid = novo()
    await voltas(cog)
    sql('INSERT INTO evento_imagem VALUES (%s, 7) ON CONFLICT (event_id) DO UPDATE SET imagem_id=7', (eid,))
    editar(eid, imagem=True)
    editar(eid, aviso='outra mudança')
    await voltas(cog)
d, _, log = rodar(imagem)
checar(d.avisos[0][1].get('embed') and d.avisos[0][1]['embed'].image.url.endswith('/api/comp-imagem/7'), 'imagem nova: vai no aviso do tópico')
checar(len(d.avisos) == 2 and not d.avisos[1][1].get('embed'), 'e só no dela')

print('\n-- aviso maior que uma mensagem do Discord')
IDS = [str(100000000000000000 + i) for i in range(120)]


async def aviso_longo(d, cog):
    eid = novo()
    await voltas(cog)
    editar(eid, avisar=','.join(IDS), aviso='✏️ mudou\n' + ' '.join(f'<@{i}>' for i in IDS) + ': a hora mudou.')
    d.quebra = {'aviso': [None, erro(503)]}               # a segunda mensagem falha uma vez
    await voltas(cog, 3)
d, _, log = rodar(aviso_longo)
textos = [t for t, _ in d.avisos]
checar(len(textos) == 2 and all(len(t) <= 2000 for t in textos), f'sai em mensagens que cabem, sem repetir a que já foi ({[len(t) for t in textos]})')
checar(all(any(f'<@{i}>' in t for t in textos) for i in IDS), 'nenhuma menção partida no meio')
checar(all(len(quem_pinga(kw)) <= 100 for _, kw in d.avisos) and sum(len(quem_pinga(kw)) for _, kw in d.avisos) == 120,
       'e cada mensagem avisa quem está nela (o Discord aceita 100 por vez)')

print('\n-- Discord falhando')


async def fora_no_redesenho(d, cog):
    eid = novo()
    await voltas(cog)
    editar(eid, title='Outra')
    d.quebra = {'redesenhar': [erro(503)] * 2}
    await voltas(cog)
    no_meio = len(d.avisos)
    await voltas(cog, 3)
    return no_meio
d, no_meio, log = rodar(fora_no_redesenho)
checar(no_meio == 0 and len(d.avisos) == 1 and no_ar(d)[1].title == 'Evento: Outra', f'fora do ar: fica na fila e sai quando volta ({no_meio}, {len(d.avisos)})')


async def recusado(d, cog):
    eid = novo()
    await voltas(cog)
    editar(eid, title='Outra')
    d.quebra = {'aviso': [erro(403)] * 50}
    await voltas(cog, se.TENTATIVAS_RECUSADO + 5)
d, _, log = rodar(recusado)
checar(d.passos.count('aviso') == se.TENTATIVAS_RECUSADO, f'tópico sem permissão: não insiste para sempre ({d.passos.count("aviso")}x)')
checar(len(d.logs) == 1 and 'Outra' in d.logs[0] and 'tópico' in d.logs[0], f'e o canal de logs fica sabendo ({d.logs})')


async def nome_travado(d, cog):
    eid = novo()
    await voltas(cog)
    editar(eid, title='Outra')
    d.quebra = {'renomear trava': [1]}
    se.ESPERA_DO_NOME, antes = 0.05, se.ESPERA_DO_NOME
    try:
        await asyncio.wait_for(voltas(cog, 3), 10)
    finally:
        se.ESPERA_DO_NOME = antes
d, _, log = rodar(nome_travado)
checar(len(d.avisos) == 1, 'o Discord só deixa trocar o nome do tópico 2 vezes em 10 min: o bot não fica esperando')


async def dois_bots(d, cog):
    eid = novo()
    await voltas(cog)
    editar(eid)
    outro, real, juntos = se.ScheduledEventsCog(Bot(d)), database.get_edicoes_pendentes, threading.Barrier(2)

    def fila():         # os dois leem antes de um deles marcar
        r = real()
        juntos.wait(10)
        return r
    database.get_edicoes_pendentes = fila
    try:
        await asyncio.gather(*(voltas(c, 1, ('edit_pending_task',)) for c in (cog, outro)))
    finally:
        database.get_edicoes_pendentes = real
d, _, log = rodar(dois_bots)
checar(len(d.avisos) == 1, f'dois bots no ar durante um deploy: um aviso só ({len(d.avisos)})')

print('\n-- o evento em cada estado')


async def antes_de_sair(d, cog):
    """Editado entre o bot ler a fila e travar o evento."""
    eid = novo()
    real = database.get_pending_post_events

    def le_e_alguem_edita():
        fila = real()
        sql("UPDATE scheduled_events SET title='Editado', slots='[{\"name\":\"Só uma\"}]' WHERE id=%s", (eid,))
        return fila
    database.get_pending_post_events = le_e_alguem_edita
    try:
        await voltas(cog, 1, ('post_pending_task',))
    finally:
        database.get_pending_post_events = real
d, _, log = rodar(antes_de_sair)
checar(no_ar(d)[0].startswith('<@&5> Editado -- ') and '0/1' in no_ar(d)[1].fields[1].value, f'editado antes de sair: já sai certo ({no_ar(d)[0]!r})')


async def enquanto_postava(d, cog):
    eid = novo(status='posting')
    editar(eid, title='Outra')
    await voltas(cog)
    parado = len(d.avisos)
    sql("UPDATE scheduled_events SET status='pending_post' WHERE id=%s", (eid,))
    await voltas(cog)
    return parado
d, parado, log = rodar(enquanto_postava)
checar(parado == 0 and len(d.avisos) == 1, f'editado enquanto saía: o aviso espera o tópico existir ({parado}, {len(d.avisos)})')


async def encerrado(d, cog):
    eid = novo()
    await voltas(cog)
    editar(eid, title='Outra')
    sql("UPDATE scheduled_events SET status='finished' WHERE id=%s", (eid,))
    await voltas(cog, 2)
    parado = len(d.avisos)
    sql("UPDATE scheduled_events SET status='pending_reopen' WHERE id=%s", (eid,))
    await voltas(cog)
    return parado
d, parado, log = rodar(encerrado)
checar(parado == 0 and any('✏️' in t for t, _ in d.avisos), f'encerrado: não avisa; reaberto: avisa ({parado}, {[t[:12] for t, _ in d.avisos]})')


async def apagado(d, cog):
    eid = novo()
    editar(eid)
    return eid, database.delete_scheduled_event(eid)
d, (eid, deu), log = rodar(apagado)
checar(deu and not sql('SELECT 1 FROM evento_edicoes WHERE event_id=%s', (eid,)), 'apagar o evento apaga as edições dele')

print('\n-- reabrir depois que os números mudaram')
AGORA = datetime.now(timezone.utc)


def digitou(quem, texto, quando):
    autor = types.SimpleNamespace(id=quem, name=f'membro{quem}', display_name=f'Membro {quem}', bot=False, roles=[])
    return types.SimpleNamespace(author=autor, content=texto, created_at=quando)


async def reabrir(d, cog, renumerou):
    eid = novo()
    await voltas(cog)
    editar(eid, vagas=('Healer', 'Arco', 'Tank'), renumerou=renumerou)
    d.historico = [digitou(111, '3', AGORA - timedelta(hours=1)), digitou(222, '1', AGORA + timedelta(hours=1))]
    sql("UPDATE scheduled_events SET status='pending_reopen' WHERE id=%s", (eid,))
    await voltas(cog)
    return sql('SELECT slot_number, discord_id FROM slot_assignments WHERE scheduled_event_id=%s ORDER BY 1', (eid,))
d, quem, log = rodar(lambda d, cog: reabrir(d, cog, True))
checar([list(q) for q in quem] == [[1, '222']], f'o "3" de antes era o Arco, e agora é o Tank: não vale mais ({quem})')
d, quem, log = rodar(lambda d, cog: reabrir(d, cog, False))
checar([list(q) for q in quem] == [[1, '222'], [3, '111']], f'sem mudar número, o que foi digitado antes continua valendo ({quem})')

print('\n-- vaga que acabou de sair')
eid = novo(status='waiting', vagas=('Maça', 'Healer', 'Arco'))
checar(database.assign_slot(eid, 4, '1', 'Ana') == 'sem_slot' and not sql('SELECT 1 FROM slot_assignments WHERE scheduled_event_id=%s', (eid,)),
       'número que não existe no evento não entra no banco')
checar(database.assign_slot(eid, 3, '1', 'Ana') == 'ok' and database.assign_slot(eid, 3, '2', 'Bia') == 'already_taken'
       and database.assign_slot(eid, 1, '1', 'Ana') == 'has_slot', 'o resto continua como era')

# O site tira a vaga 2 enquanto alguém digita "2": quem segura a tabela primeiro é o site.
eid = novo(status='waiting', vagas=('Maça', 'Healer'))
site = database.get_connection()
c = site.cursor()
c.execute('LOCK TABLE slot_assignments IN SHARE ROW EXCLUSIVE MODE')
c.execute("UPDATE scheduled_events SET slots='[{\"name\":\"Maça\"}]' WHERE id=%s", (eid,))
resposta = []
digitando = threading.Thread(target=lambda: resposta.append(database.assign_slot(eid, 2, '9', 'Caio')))
digitando.start()
time.sleep(0.5)
esperou = not resposta
site.commit()
digitando.join(10)
database.release(site)
checar(esperou and resposta == ['sem_slot'], f'digitou no instante em que a vaga saía: espera a edição e não entra numa vaga que não existe ({esperou}, {resposta})')


async def textos_da_vaga(d, cog):
    respostas = []

    async def responder(message, texto, *a, **kw):
        respostas.append(texto)
    cog._responder_e_limpar = responder
    real = database.assign_slot
    database.assign_slot = lambda *a: 'sem_slot'
    try:
        redesenha = await cog._entrar_no_slot(None, {'id': 1}, 5, '1', 'Ana')
        novo()
        await voltas(cog)
        quem = types.SimpleNamespace(id=1, name='puxador', display_name='Puxador')
        pessoa = types.SimpleNamespace(id=2, display_name='Ana', bot=False)
        do_comando = await cog._colocar_no_slot(Topico(d, next(iter(d.topicos))), quem, pessoa, '2')
    finally:
        database.assign_slot = real
    return redesenha, respostas, do_comando
d, (redesenha, respostas, do_comando), log = rodar(textos_da_vaga)
checar(not redesenha and len(respostas) == 1 and '5' in respostas[0] and 'mudar' in respostas[0], f'quem digitou lê que as vagas mudaram ({respostas})')
checar(do_comando.startswith('❌') and '2' in do_comando and 'mudar' in do_comando, f'e o /adicionar_no_ping também ({do_comando!r})')

if falhas:
    print(f'\n{len(falhas)} FALHA(S)')
    raise SystemExit(1)
print('\ntudo ok')
