"""Fechar o ticket de regear com o pedido na mão da staff (BUG-R1, revisão de dezembro).

Antes, qualquer pessoa no ticket, até o player, clicava em Fechar: o pedido enviado
ou aprovado virava "cancelado", saía da lista de compras e ninguém ficava sabendo.
O rodapé do ticket ainda dizia "Clique em Fechar quando resolver". Reabrir não
devolvia o pedido.

Agora, com o pedido enviado, aprovado ou pagando, só a staff fecha (o player recebe
uma resposta só para ele). Fechar e reabrir passam o nome de quem clicou, e reabrir
devolve o pedido. O SQL de cancelar e devolver está no test_regear_fechar_real.py.

Executa os botões reais com Discord e banco de mentira. Uso:  python test_regear_fechar.py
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
import regear
import tickets

estado = {}       # status_do_canal -> status | Exception ; restaurar_por_canal -> retorno
consultas = []


async def run_db(fn, *a):
    consultas.append(fn.__name__)
    nome = fn.__name__
    if nome == 'status_do_canal':
        v = estado.get('status')
        if isinstance(v, Exception):
            raise v
        return v
    if nome == 'reopen_ticket_db':
        return True
    if nome == 'get_ticket_type_by_channel':
        return estado.get('tipo', 'regear')
    if nome == 'get_ticket_category':
        return None
    if nome == 'restaurar_por_canal':
        return estado.get('restaurar')
    if nome in ('get_config', 'get_pedido', 'get_itens'):
        return None
    raise AssertionError(f'run_db inesperado: {nome}')

database.run_db = run_db

arquivados = []


async def arquivar_falso(channel, guild, mensagem_botao=None, quem=None):
    arquivados.append(quem)

tickets.arquivar_ticket = arquivar_falso


async def nada(*a, **k):
    return None

regear.atualizar_lista = nada
regear.pedir_lista = lambda guild: None     # redesenho à parte (OPS-05): test_regear_lista
regear.atualizar_carrinho = nada


class Resp:
    def __init__(self):
        self.privadas, self.defers = [], []

    async def send_message(self, texto, ephemeral=False, **kw):
        self.privadas.append((texto, ephemeral))

    async def defer(self, **kw):
        self.defers.append(kw)


class Follow:
    def __init__(self):
        self.msgs = []

    async def send(self, texto, **kw):
        self.msgs.append(texto)


class Canal:
    def __init__(self, nome):
        self.id, self.name, self.mention, self.category = 100, nome, '#ticket', None
        self.overwrites, self.enviadas = {}, []

    async def send(self, texto, **kw):
        self.enviadas.append(texto)

    async def edit(self, **kw):
        pass


def interacao(nome_canal='🎫│regear-fulano'):
    guild = types.SimpleNamespace(default_role='todos', categories=[], get_channel=lambda i: None)
    msg = types.SimpleNamespace(edit=nada)
    return types.SimpleNamespace(user=types.SimpleNamespace(display_name='Fulano', id=9),
                                 channel=Canal(nome_canal), guild=guild, message=msg,
                                 response=Resp(), followup=Follow())


def botao(view, custom_id):
    return next(x for x in view.children if getattr(x, 'custom_id', '') == custom_id)


async def fechar(status, staff=False, nome_canal='🎫│regear-fulano'):
    estado['status'] = status
    regear.e_staff = lambda m: staff
    tickets.is_financial = lambda m: False
    arquivados.clear(); consultas.clear()
    i = interacao(nome_canal)
    await botao(tickets.CloseTicketView(), 'xnm:fechar_ticket').callback(i)
    return i


async def main():
    print('-- player fecha com o pedido na mão da staff')
    for st in ('aprovado', 'enviado', 'pagando'):
        i = await fechar(st)
        checar(not arquivados, f'pedido {st}: o ticket NÃO fecha')
        checar(i.response.privadas and i.response.privadas[0][1] is True
               and 'staff' in i.response.privadas[0][0],
               f'pedido {st}: resposta só para quem clicou, falando da staff ({i.response.privadas})')
        checar(not i.response.defers, f'pedido {st}: sem defer público antes da recusa')

    print('\n-- staff fecha')
    i = await fechar('aprovado', staff=True)
    checar(arquivados == ['Fulano'], f'staff fecha, e o arquivar sabe quem foi ({arquivados})')

    print('\n-- player fecha o que ainda é dele')
    for st in ('montando', 'recusado', None):
        await fechar(st)
        checar(arquivados == ['Fulano'], f'pedido {st}: fecha normal ({arquivados})')

    print('\n-- ticket que não é de regear')
    await fechar('aprovado', nome_canal='🎫│suporte-fulano')
    checar(arquivados == ['Fulano'] and 'status_do_canal' not in consultas,
           'fecha sem consultar pedido de regear')

    print('\n-- banco falha ao conferir o pedido')
    i = await fechar(RuntimeError('banco fora'))
    checar(not arquivados, 'na dúvida, não fecha (nem cancela o pedido)')
    checar(i.response.privadas and 'Não consegui' in i.response.privadas[0][0],
           f'avisa só quem clicou ({i.response.privadas})')

    print('\n-- reabrir devolve o pedido')
    tickets.is_financial = lambda m: True
    tickets.categoria_com_espaco = lambda guild, cat, nome: nada()
    estado['restaurar'] = (41, 'aprovado', 0)
    i = interacao()
    await botao(tickets.ReopenTicketView(), 'xnm:reabrir_ticket').callback(i)
    checar('restaurar_por_canal' in consultas, 'reabrir tenta devolver o pedido')
    checar(any('#41' in t and 'aprovado' in t for t in i.channel.enviadas),
           f'avisa no ticket que o pedido voltou para aprovado ({i.channel.enviadas})')

    estado['restaurar'] = (41, 'enviado', 1)
    i = interacao()
    await botao(tickets.ReopenTicketView(), 'xnm:reabrir_ticket').callback(i)
    checar(any('outro pedido' in t and 'aprovar de novo' in t for t in i.channel.enviadas),
           f'morte que entrou em outro pedido: pede para aprovar de novo ({i.channel.enviadas})')

    estado['restaurar'] = None
    consultas.clear()
    estado['tipo'] = 'suporte'
    i = interacao('✅│suporte-fulano')
    await botao(tickets.ReopenTicketView(), 'xnm:reabrir_ticket').callback(i)
    checar('restaurar_por_canal' not in consultas, 'ticket de suporte não mexe em regear')
    estado['tipo'] = 'regear'


asyncio.run(main())
if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: pedido na mão da staff só a staff fecha, e reabrir devolve')
