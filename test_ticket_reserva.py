"""Falha ao abrir ticket não deixa a pessoa trancada pra sempre.

Revisão de 29/10 (B-05): a vaga é reservada no banco antes de criar o canal.
Só a criação do canal soltava a reserva quando falhava; um erro antes dela
(get_permission_roles devolve None em falha de banco -> TypeError) deixava a
reserva presa, e todo clique seguinte respondia "Você já tem um ticket aberto:
já existe" — sem canal nenhum, sem saída a não ser mexer no banco.

Executa o botão com Discord e banco de mentira. Uso:  python test_ticket_reserva.py
"""
import asyncio
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import database
import tickets

resp, chamadas = {}, []


async def run_db(fn, *args):
    chamadas.append(fn.__name__)
    v = resp.get(fn.__name__)
    return v(*args) if callable(v) else v

database.run_db = run_db


class Follow:
    def __init__(self): self.msgs = []
    async def send(self, t, **kw): self.msgs.append(t)


class Canal:
    def __init__(self): self.id, self.apagado = 555, False
    mention = '#ticket'
    async def delete(self, **kw): self.apagado = True
    async def send(self, *a, **kw): pass


async def rodar():
    criados = []

    async def criar(**kw):
        c = Canal(); c.kw = kw; criados.append(c); return c

    novas = []

    async def criar_categoria(nome):
        c = types.SimpleNamespace(name=nome, channels=[]); novas.append(c); guild.categories.append(c); return c

    guild = types.SimpleNamespace(default_role='todos', me='bot', roles=[], create_text_channel=criar,
                                  get_channel=lambda i: None, categories=[], create_category=criar_categoria)
    class Membro:   # precisa ser hashable: vira chave do overwrites
        id, display_name, name, mention = 9, 'Fulano', 'fulano', '@f'
        display_avatar = types.SimpleNamespace(url='')
    user = Membro()

    async def defer(**kw): pass

    def inter():
        return types.SimpleNamespace(guild=guild, user=user, channel=types.SimpleNamespace(category=None),
                                     response=types.SimpleNamespace(defer=defer), followup=Follow())

    botao = tickets.TicketButton('suporte')

    print('\n-- banco falha ao ler os cargos do ticket')
    resp.clear(); chamadas.clear()
    resp.update(reservar_ticket=42, get_ticket_category=None, get_permission_roles=None)
    i = inter()
    try:
        await botao.callback(i)
    except Exception as e:
        print(f'  (exceção escapou: {e!r})')
    checar('cancelar_reserva_ticket' in chamadas, f'solta a reserva ({chamadas})')
    checar(i.followup.msgs and 'Não consegui' in i.followup.msgs[-1], f'avisa ({i.followup.msgs})')
    checar(not criados, 'não cria canal sem saber quem pode ver')

    print('\n-- canal criado mas o banco não registrou')
    resp.clear(); chamadas.clear(); criados.clear()
    resp.update(reservar_ticket=43, get_ticket_category=None, get_permission_roles=[],
                confirmar_ticket=False)
    i = inter()
    try:
        await botao.callback(i)
    except Exception as e:
        print(f'  (exceção escapou: {e!r})')
    checar('cancelar_reserva_ticket' in chamadas, 'solta a reserva')
    checar(criados and criados[0].apagado, 'apaga o canal órfão')

    # BUG-T1 (revisão de dezembro): em 14/12 o ticket não abria porque a categoria
    # do tipo tinha 50 canais, o máximo do Discord. Só o arquivar e o reabrir
    # usavam a categoria de continuação; a criação ia direto na lotada.
    print('\n-- categoria do tipo lotada (50 canais)')
    resp.clear(); chamadas.clear(); criados.clear()
    cheia = types.SimpleNamespace(name='Tickets Regear', channels=[object()] * tickets.MAX_POR_CATEGORIA)
    guild.categories[:] = [cheia]
    resp.update(reservar_ticket=44, get_ticket_category=cheia, get_permission_roles=[],
                confirmar_ticket=True, get_ticket_message=None, get_config='77')
    logs = []

    class CanalLog:
        async def send(self, texto, **kw): logs.append(texto)

    guild.get_channel = lambda i: CanalLog() if i == 77 else None
    i = inter()
    try:
        await botao.callback(i)
    except Exception as e:
        print(f'  (exceção escapou: {e!r})')
    checar(criados and criados[0].kw.get('category') is not cheia,
           f'não cria o canal na categoria lotada ({criados and getattr(criados[0].kw.get("category"), "name", None)})')
    checar(criados and getattr(criados[0].kw.get('category'), 'name', '') == 'Tickets Regear 2',
           'cria na continuação "Tickets Regear 2"')
    checar('cancelar_reserva_ticket' not in chamadas, 'o ticket abre (a reserva fica)')
    checar(not any('Não consegui' in m for m in i.followup.msgs), f'sem aviso de erro ({i.followup.msgs})')
    checar(any('Tickets Regear 2' in m and '/arquivar' in m for m in logs),
           f'avisa no canal de logs que abriu a continuação ({logs})')

    # UX-9: dizia "Você já tem um ticket aberto: canal não encontrado" e mais nada. No
    # regear, mandava pôr a morte nova num canal que não existe mais.
    print('\n-- já tem ticket aberto: diz onde está e o que fazer')
    guild.get_channel = lambda i: Canal() if i == 555 else None
    for tipo, canal, diz, faca in (
            ('suporte', '555', '#ticket', 'fechar ticket'),
            ('regear', '555', '#ticket', 'adicione a morte nova nele'),
            ('suporte', '556', 'não existe mais', 'avise quem cuida do bot'),
            ('regear', '556', 'não existe mais', 'avise quem cuida do bot'),
            ('suporte', database.RESERVA_PREFIXO + '9:suporte', 'sendo criado', 'avise quem cuida do bot')):
        resp.clear()
        resp.update(reservar_ticket=None, get_open_ticket={'channel_id': canal})
        i = inter()
        await tickets.TicketButton(tipo).callback(i)
        dito = i.followup.msgs[-1]
        checar(diz in dito and faca in dito.lower(), f'{tipo}, {canal}: {dito!r}')
    checar(not criados[1:], 'e não cria outro canal')


asyncio.run(rodar())
print()
if falhas:
    print(f'{len(falhas)} FALHA(S)')
    sys.exit(1)
print('tudo ok')
