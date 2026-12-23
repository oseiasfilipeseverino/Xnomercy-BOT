"""Erro que não derruba ninguém ainda precisa aparecer no log (revisão do código, 22/12/2026).

O bot tinha dezenas de `except Exception: pass`. Em quase todos a ideia era boa (uma
DM fechada não pode parar um pagamento), mas o mesmo `pass` escondia o defeito de
verdade: a call que nunca é apagada, o evento de data ilegível que nunca avisa ninguém.

Regra: o esperado (DM fechada, mensagem já apagada, pessoa fora da call) passa quieto;
o resto não derruba nada, mas sai na saída de erro. Onde o silêncio é de propósito, um
comentário no próprio except diz por quê.

Três partes: (1) as funções de verdade, com o Discord e o banco quebrados; (2) nenhum
except largo calado sem explicação, no bot inteiro; (3) as funções que cuidam disso.

Uso:  python test_erro_em_silencio.py
"""
import ast
import asyncio
import contextlib
import io
import os
import pathlib
import sys
import tokenize
import types

os.environ['DATABASE_URL'] = 'postgresql://x:x@127.0.0.1:1/x'
AQUI = pathlib.Path(__file__).parent
sys.path.insert(0, str(AQUI))
from discord.ext import tasks
tasks.Loop.start = lambda self, *a, **k: None      # nenhum laço de verdade roda

import discord
import albion_register
import bank
import database
import discord_utils
import events
import price_updater
import scheduled_events
import view_utils

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


def rodar(fazer):
    """(o que devolveu, o que saiu na saída de erro). Exceção que escapa volta como resultado."""
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        try:
            r = fazer()
            if asyncio.iscoroutine(r):
                r = asyncio.run(r)
        except Exception as e:
            r = e
    return r, err.getvalue()


def recusa(classe, status, code, texto):
    return classe(types.SimpleNamespace(status=status, reason=texto), {'code': code, 'message': texto})


DM_FECHADA = recusa(discord.Forbidden, 403, 50007, 'DM fechada')
JA_APAGADA = recusa(discord.NotFound, 404, 10008, 'mensagem desconhecida')
CLIQUE_VENCIDO = recusa(discord.NotFound, 404, 10062, 'clique vencido')
FORA_DE_CALL = recusa(discord.HTTPException, 400, 40032, 'fora de call')
SEM_PERMISSAO = recusa(discord.Forbidden, 403, 50013, 'sem permissao no canal')
REDE = RuntimeError('a rede caiu')


def coisa(erro=None, **k):
    """Mensagem, canal ou pessoa: anota o que fizeram com ela e levanta `erro`, se houver."""
    feito = []

    def acao(nome):
        async def fazer(*a, **kw):
            feito.append(nome)
            if erro:
                raise erro
        return fazer
    return types.SimpleNamespace(feito=feito, **{n: acao(n) for n in ('send', 'delete', 'move_to')}, **k)


banco, chamadas = {}, []


async def run_db(fn, *a, **k):
    """Banco de mentira: `banco` diz o que cada função devolve (ou o erro que ela levanta)."""
    chamadas.append(fn.__name__)
    v = banco.get(fn.__name__)
    if isinstance(v, Exception):
        raise v
    return v


async def nada(*a, **k):
    pass


def get_config(*a, **k):
    return ''                       # quem chamar direto, sem o run_db, não vai à rede

database.run_db, database.get_config = run_db, get_config
for modulo in (events, scheduled_events, price_updater):
    modulo.asyncio = types.SimpleNamespace(Lock=asyncio.Lock, get_event_loop=asyncio.get_event_loop, sleep=nada)

print('-- (1) o defeito aparece, e ninguém é derrubado')
canal = coisa(SEM_PERMISSAO)
banco['get_config'] = '10'
r, err = rodar(lambda: albion_register._log(types.SimpleNamespace(get_channel=lambda i: canal), discord.Embed(title='x')))
checar(r is None and 'sem permissao no canal' in err, f'registro: o aviso que não entra no canal de logs aparece ({err!r})')
checar('get_config' in chamadas, 'registro: a consulta passa pelo run_db (direta, ela para o bot inteiro)')


def encerrar(call):
    banco.update(get_event={'voice_channel_id': '20', 'channel_id': ''}, finish_event=True, get_config='')
    servidor = types.SimpleNamespace(id=1, me='bot', get_channel=lambda i: call,
                                     voice_channels=[coisa(name='Aguardando Conteúdo')])
    return rodar(lambda: events._do_finalize(servidor, 7, 'Ana'))


# Uma pessoa saiu da call no meio, outra deu erro, e a call não pôde ser apagada.
r, err = encerrar(coisa(SEM_PERMISSAO, members=[coisa(FORA_DE_CALL), coisa(REDE)]))
checar(r is True, f'encerrar evento: termina mesmo assim ({r!r})')
checar('sem permissao no canal' in err, f'encerrar evento: a call que não foi apagada aparece ({err!r})')
checar('a rede caiu' in err, 'encerrar evento: a pessoa que não foi movida também')
checar('fora de call' not in err, 'encerrar evento: quem saiu da call no meio não vira linha de erro')
r, err = encerrar(coisa(JA_APAGADA, members=[]))
checar(r is True and err == '', f'encerrar evento: call que já tinha sido apagada passa quieta ({err!r})')

cog = scheduled_events.ScheduledEventsCog(types.SimpleNamespace(guilds=[]))
banco['get_active_scheduled_events'] = [{'id': 44, 'title': 'ZvZ', 'status': 'waiting', 'scheduled_time': 'amanhã às 9'}]
voltas = [rodar(lambda: scheduled_events.ScheduledEventsCog.notification_task.coro(cog))[1] for _ in range(3)]
checar('44' in voltas[0] and 'amanhã às 9' in voltas[0], f'evento com data ilegível aparece ({voltas[0]!r})')
checar(voltas[1:] == ['', ''], 'evento com data ilegível: uma vez só, a rotina roda de minuto em minuto')

pessoas = {1: coisa(DM_FECHADA), 2: coisa(REDE), 3: coisa()}


async def fetch_user(i):
    return pessoas[i]

cog.bot.fetch_user = fetch_user
banco['get_slot_assignments'] = [{'discord_id': '1'}, {'discord_id': '2'}, {'discord_id': '3'}]
r, err = rodar(lambda: cog._notify_dm({'id': 7, 'title': 'ZvZ', 'thread_id': '', 'channel_id': ''}, 30, 30))
checar(pessoas[3].feito == ['send'], 'aviso do evento: quem vem depois do erro recebe a DM')
checar('a rede caiu' in err and 'DM fechada' not in err, f'aviso do evento: DM fechada passa quieta, erro aparece ({err!r})')


def erro_no_botao(resposta):
    clique = types.SimpleNamespace(guild=object(), response=types.SimpleNamespace(is_done=lambda: True), followup=resposta)
    banco['get_config'] = REDE
    return rodar(lambda: view_utils.LoggedView.on_error(None, clique, ValueError('original'), None))


resposta = coisa()
r, err = erro_no_botao(resposta)
checar('original' in err and 'a rede caiu' in err, f'erro num botão: o aviso que não foi ao canal de logs aparece ({err!r})')
checar(resposta.feito == ['send'], 'erro num botão: e a pessoa recebe a resposta')
r, err = erro_no_botao(coisa(CLIQUE_VENCIDO))
checar(r is None and 'clique vencido' in err, 'erro num botão: a resposta que não chegou também aparece')

# /pagar_saldo de quem não tem saldo, com o banco caindo na hora de ler o saldo.
ditas = []


async def anotar(interaction, texto):
    ditas.append(texto)


async def cem(interaction, valor):
    return 100
bank.is_financial, bank._ler_valor, bank.so_para_quem_pediu = (lambda m: True), cem, anotar
banco.update(_resolve_members=([types.SimpleNamespace(id=5, display_name='Ana')], []), debit_player_balance=None, fmt_saldo=REDE)
lider = types.SimpleNamespace(guild=None, user=types.SimpleNamespace(display_name='Bia'), response=types.SimpleNamespace(defer=nada))
r, err = rodar(lambda: bank.BankCog.pagar_saldo.callback(None, lider, '@Ana', '100', ''))
checar(ditas and 'Ana (tem só ?)' in ditas[0], f'pagar: sem conseguir ler o saldo, a resposta sai com "?" ({ditas or r!r})')
checar('a rede caiu' in err, f'pagar: e o motivo do "?" aparece ({err!r})')


class Conexao:
    """Conexão caída: tudo nela dá erro, inclusive desfazer e fechar."""
    def __init__(self):
        self.pedidos = []

    def _erro(self, nome):
        self.pedidos.append(nome)
        raise RuntimeError(f'{nome} na conexao caida')

    def cursor(self): self._erro('cursor')
    def rollback(self): self._erro('rollback')
    def close(self): self._erro('close')


caida, resposta_aodp = Conexao(), [{'item_id': 'T4_X', 'city': 'Caerleon', 'quality': 1, 'sell_price_min': 10}]
price_updater.ALL_ITEMS[:] = ['T4_X']
price_updater._get_conn, price_updater._get_demand_items = (lambda: caida), (lambda limit=200: [])
price_updater._get_active_alerts = lambda: []
price_updater._session = types.SimpleNamespace(
    get=lambda u, timeout=15: types.SimpleNamespace(ok=True, status_code=200, json=lambda: resposta_aodp))
r, err = rodar(price_updater.update_prices_once)
checar(r == 0 and err.count('\n') == 1 and 'cursor na conexao caida' in err, f'preços: o banco caiu, uma linha só no log ({err!r})')
checar(caida.pedidos[-1] == 'close', f'preços: e a conexão suspeita é fechada ({caida.pedidos})')
resposta_aodp = ['isto não é um preço']
r, err = rodar(price_updater.update_prices_once)
checar(r == 0 and err.count('\n') == 1 and 'price_updater' in err, f'preços: resposta ilegível da AODP aparece no log ({err!r})')

print('\n-- (1b) tópico de inscrição: o bot responde e limpa')
EVENTO = {'id': 7, 'title': 'ZvZ', 'status': 'done', 'slots': '["Tank", "Healer"]'}


def digitar(numero, erro_ao_apagar=None, **do_banco):
    """(resposta do bot, se ela foi apagada, se a mensagem da pessoa foi apagada, log)."""
    banco.update(get_scheduled_event_by_thread=EVENTO, get_player_slot=1, assign_slot='ok')
    banco.update(do_banco)
    topico, resposta, ditas = object.__new__(discord.Thread), coisa(erro_ao_apagar), []
    topico.id = 99

    async def reply(texto, **k):
        ditas.append(texto)
        return resposta
    msg = coisa(erro_ao_apagar, content=numero, channel=topico, reply=reply,
                author=types.SimpleNamespace(bot=False, id=5, display_name='Ana'))
    r, err = rodar(lambda: cog.on_message(msg))
    return ' '.join(ditas) or repr(r), resposta.feito == ['delete'], msg.feito == ['delete'], err


for caso, frase, some_junto, (texto, apagou_resposta, apagou_pedido, _) in (
        ('slot ocupado', 'já está ocupado', True, digitar('2', assign_slot='already_taken')),
        ('já está em outro slot', 'já está no slot **1**', True, digitar('2', assign_slot='has_slot')),
        ('número fora da lista', 'Escolha entre 1 e 2', True, digitar('9')),
        ('evento encerrado', 'já foram encerradas', False,
         digitar('2', get_scheduled_event_by_thread=None, get_scheduled_event_by_thread_any_status=EVENTO)),
        ('banco fora', 'Digite o número de novo', False, digitar('2', get_scheduled_event_by_thread=REDE))):
    checar(frase in texto and apagou_resposta, f'{caso}: responde e depois apaga a resposta ({texto[:60]!r})')
    checar(apagou_pedido == some_junto, f'{caso}: a mensagem da pessoa {"some junto" if some_junto else "fica"}')
for caso in ({'assign_slot': 'already_taken'}, {'assign_slot': 'has_slot'}):
    err = digitar('2', SEM_PERMISSAO, **caso)[3]
    checar(err.count('\n') == 2 and 'sem permissao' in err, f'{caso["assign_slot"]}: sem poder apagar, o motivo aparece ({err!r})')
    checar(digitar('2', JA_APAGADA, **caso)[3] == '', f'{caso["assign_slot"]}: mensagem já apagada passa quieta')

print('\n-- (2) nenhum except largo calado sem explicação')
GENERICOS = {'Exception', 'BaseException'}


def largo(tipo):
    if isinstance(tipo, ast.Tuple):
        return any(largo(x) for x in tipo.elts)
    return tipo is None or isinstance(tipo, ast.Name) and tipo.id in GENERICOS


def largos(fonte):
    """[(linha, calado?)] de cada except largo e de cada suppress(Exception).

    Calado: não levanta, não escreve no log, não usa o erro, e nenhum comentário diz por quê."""
    com_nota = {t.start[0] for t in tokenize.generate_tokens(io.StringIO(fonte).readline) if t.type == tokenize.COMMENT}
    achados = []
    for n in ast.walk(ast.parse(fonte)):
        if isinstance(n, ast.ExceptHandler) and largo(n.type):
            fala = any(isinstance(x, ast.Raise) or isinstance(x, ast.Name) and x.id in (n.name, 'print', 'log_channel')
                       for parte in n.body for x in ast.walk(parte))
        elif isinstance(n, (ast.With, ast.AsyncWith)) and any(
                isinstance(i.context_expr, ast.Call) and ast.unparse(i.context_expr.func).endswith('suppress')
                and any(map(largo, i.context_expr.args)) for i in n.items):
            fala = False
        else:
            continue
        achados.append((n.lineno, not fala and not com_nota & set(range(n.lineno, n.end_lineno + 1))))
    return achados


TENTA = 'try:\n    x()\nexcept {}:\n    {}\n'
for fonte, calado, rotulo in (
        (TENTA.format('Exception', 'pass'), True, 'except Exception: pass'),
        ('try:\n    x()\nexcept:\n    pass\n', True, 'except sem tipo'),
        (TENTA.format('Exception as e', 'y = 0'), True, 'captura o erro e não usa'),
        (TENTA.format('(ValueError, Exception)', 'y = 0'), True, 'Exception no meio de outros'),
        ('with contextlib.suppress(Exception):\n    x()\n', True, 'suppress(Exception)'),
        (TENTA.format('Exception', 'pass   # o erro de cima é o que importa'), False, 'com o motivo ao lado'),
        (TENTA.format('Exception as e', 'print(e)'), False, 'escreve no log'),
        (TENTA.format('Exception as e', 'ultimo = e'), False, 'guarda o erro'),
        (TENTA.format('Exception', 'raise'), False, 'levanta de novo')):
    checar([c for _, c in largos(fonte)] == [calado], f'o detector {"acusa" if calado else "aceita"}: {rotulo}')
checar(largos(TENTA.format('discord.NotFound', 'pass')) == [], 'o detector ignora except de um erro só')

vistos, mudos = 0, []
for arq in sorted(AQUI.glob('*.py')):
    if not arq.name.startswith('test'):
        achados = largos(arq.read_text(encoding='utf-8'))
        vistos += len(achados)
        mudos += [f'{arq.name}:{linha}' for linha, calado in achados if calado]
checar(vistos > 150, f'a varredura achou os except largos ({vistos}); se achar 0, o teste não vale')
checar(not mudos, f'nenhum calado sem explicação ({len(mudos)}: {", ".join(mudos[:12])}{" ..." if len(mudos) > 12 else ""})')

print('\n-- (3) as funções que cuidam disso')


def dentro(erro, *esperados):
    def tentar():
        with discord_utils.sem_derrubar('lugar', *esperados):
            if erro:
                raise erro
            return 'voltou de dentro'
        return 'seguiu'
    return rodar(tentar)


checar(dentro(REDE) == ('seguiu', "[lugar] RuntimeError('a rede caiu')\n"), 'sem_derrubar: segue em frente e diz onde foi')
checar(dentro(DM_FECHADA, *discord_utils.DM_FECHADA) == ('seguiu', ''), 'sem_derrubar: o esperado passa quieto')
checar(dentro(REDE, *discord_utils.DM_FECHADA)[1] != '', 'sem_derrubar: o que não era esperado aparece')
checar(dentro(None) == ('voltou de dentro', ''), 'sem_derrubar: sem erro, não muda nada')
try:
    with discord_utils.sem_derrubar('lugar'):
        raise asyncio.CancelledError
    cancelou = False
except asyncio.CancelledError:
    cancelou = True
checar(cancelou, 'sem_derrubar: tarefa cancelada (bot desligando) continua cancelada')

for erro, linha in ((None, False), (FORA_DE_CALL, False), (SEM_PERMISSAO, True), (REDE, True)):
    pessoa = coisa(erro)
    r, err = rodar(lambda p=pessoa: discord_utils.mover_de_call(p, 'destino', 'lugar'))
    checar(r is None and pessoa.feito == ['move_to'] and bool(err) == linha,
           f'mover_de_call com {type(erro).__name__}: {"aparece" if linha else "quieto"} ({err!r})')
for funcao, pedido in ((database.desfazer, 'rollback'), (database.fechar, 'close'), (price_updater._fechar, 'close')):
    conn = Conexao()
    checar(rodar(lambda f=funcao, c=conn: f(c)) == (None, '') and conn.pedidos == [pedido],
           f'{funcao.__module__}.{funcao.__name__}: tenta uma vez e não vira um segundo erro')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: o que falha sem derrubar ninguém aparece no log')
