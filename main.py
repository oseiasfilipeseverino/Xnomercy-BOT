import cores
import sys
# Saída linha a linha. No Railway não há terminal, então o Python acumulava os
# prints num buffer e só despejava quando algum usava flush=True — no bot, o
# [saude] de 5 em 5 minutos. Os horários do log saíam errados em até 5 min
# (o "Evento postado" do evento 705 marcou 08:43:08; o tópico foi criado às
# 08:42:35), e numa queda o que foi escrito por último — justamente o que
# explicaria a queda — se perdia junto com o buffer.
sys.stdout.reconfigure(line_buffering=True)
import asyncio
import logging
import os
import discord
from discord.ext import commands
from dotenv import load_dotenv
import database
import permissions
import config
from discord_utils import sem_derrubar
from price_updater import start_price_updater   # ← LINHA ADICIONADA

load_dotenv()

intents = discord.Intents.default()
intents.message_content = True
intents.members         = True
intents.guild_messages  = True

# Padrão do bot inteiro: nunca @everyone/@here nem cargo. Várias respostas
# repetem texto de terceiros (título de evento, apelido) e não passavam
# allowed_mentions — um apelido "@everyone" pingava o servidor (revisão de
# 29/10, B-21). O post do evento libera o ping escolhido com mencoes_do_ping;
# menção de pessoa continua valendo (o ticket avisa quem abriu).
bot = commands.Bot(command_prefix='!', intents=intents,
                   allowed_mentions=discord.AllowedMentions(everyone=False, roles=False,
                                                            users=True, replied_user=True))


@bot.event
async def on_command_error(ctx, error):
    # O bot só usa comandos de barra; o "!" fica ligado, e "!play" e outros
    # comandos dos bots de música caíam aqui como erro no log (revisão de
    # 12/2026, OPS-06). Comando que não existe é ignorado; o resto segue o padrão.
    if isinstance(error, commands.CommandNotFound):
        return
    await commands.Bot.on_command_error(bot, ctx, error)

# Kill Feed (killfeed.py) DESLIGADO em 18/10/2026 a pedido do Oseias. O codigo, o canal
# e o estado (config 'killfeed_estado') ficam; pra religar, e' so voltar 'killfeed' pra lista.
COGS = ['tickets', 'regear', 'events', 'bank', 'members', 'welcome', 'setup', 'scheduled_events', 'energy_notifications', 'weekly_report', 'auto_purge', 'market', 'help_cmd', 'albion_register', 'site_splits', 'conciliacao', 'backup', 'vigia', 'advertencias']

@bot.event
async def on_message(message):
    await bot.process_commands(message)

# discord.py chama on_ready de novo a cada reconexão (não só na 1ª conexão) — sem essa
# trava, cada reconexão criava outra task de start_price_updater() rodando em paralelo
# (loop de 30min duplicado, dobrando as chamadas à API do Albion e ao banco).
_price_updater_started = False
_vigia_iniciado = False
# As tabelas e o registro dos comandos também eram refeitos a cada reconexão (PERF-06,
# revisão de 12/2026). Aqui fica o que já deu certo neste processo; o que falhou sai da
# lista e ganha outra chance na próxima reconexão.
_feito = set()


async def _registrar_comandos() -> bool:
    """Registra os comandos de barra no Discord. True se deu tudo certo."""
    try:
        # Sincroniza comandos administrativos SÓ no servidor autorizado (config.GUILD_ID) —
        # sem isso, o bot sincronizava (e liberava) comandos admin em QUALQUER servidor
        # que estivesse, incluindo servidores de teste com cargos de mesmo nome.
        home_guild = config.get_home_guild(bot)
        if home_guild:
            guild_obj = discord.Object(id=home_guild.id)
            bot.tree.copy_global_to(guild=guild_obj)
            synced = await bot.tree.sync(guild=guild_obj)
            print('✅  ' + str(len(synced)) + ' comandos em: ' + home_guild.name)
        else:
            print('❌  Nenhum servidor encontrado pra sincronizar comandos.')
        if not config.GUILD_ID:
            print('⚠️  GUILD_ID não configurado no ambiente — usando fallback por nome (menos seguro).')

        # Comando guild-scoped nunca aparece em DM, não importa o allowed_contexts do
        # comando — só comando sincronizado GLOBALMENTE pode. Por isso, além da cópia
        # de sempre pro servidor principal (acima), sincroniza GLOBALMENTE só os 4
        # comandos de mercado (marcados allowed_contexts(dms=True) em market.py) —
        # os únicos que o usuário pediu pra funcionar em conversa privada com o bot.
        # Remove os outros do bucket global temporariamente pra não vazar comando
        # administrativo (ex: /depositar_evento) pra fora do servidor autorizado —
        # exatamente o problema que a sincronização por guild (acima) já evita —
        # e devolve todos ao bucket depois, pra não bagunçar o próximo on_ready
        # (reconexão) que depende do bucket completo pra copiar de novo pro servidor.
        try:
            DM_COMMANDS = {'preco', 'alerta_preco', 'meus_alertas', 'remover_alerta'}
            all_global = list(bot.tree.get_commands())
            removed = [c for c in all_global if c.name not in DM_COMMANDS]
            for c in removed:
                bot.tree.remove_command(c.name)
            dm_synced = await bot.tree.sync()
            for c in removed:
                bot.tree.add_command(c)
            print('✅  ' + str(len(dm_synced)) + ' comando(s) global(is)/DM: ' +
                  ', '.join(c.name for c in dm_synced))
            return bool(home_guild)
        except Exception as e:
            print('❌  Erro ao sincronizar comandos globais (DM): ' + str(e), file=sys.stderr)
    except Exception as e:
        print('❌  Erro ao sincronizar: ' + str(e), file=sys.stderr)
    return False


@bot.event
async def on_ready():
    global _price_updater_started
    # Banco fora no boot não pode derrubar o resto do on_ready (sync dos
    # comandos, price_updater, vigia) até a próxima reconexão (B-27). As
    # tabelas já existem; o init_db roda de novo no próximo on_ready.
    if 'tabelas' not in _feito:
        _feito.add('tabelas')
        try:
            await database.run_db(database.init_db)
        except Exception as e:
            _feito.discard('tabelas')
            print(f'⚠️  init_db falhou no boot (segue sem ele): {e!r}', file=sys.stderr)
    print('✅  XnoMercy Bot online como ' + str(bot.user))
    # Carrega as permissoes pra memoria ANTES de o pessoal comecar a usar
    # comandos — senao a primeira checagem de cada uma ainda paga a consulta
    # sincrona, justo no momento de maior movimento (logo depois do boot).
    await permissions.aquecer()
    if 'comandos' not in _feito:
        _feito.add('comandos')      # antes de começar: outra reconexão no meio não registra em dobro
        if not await _registrar_comandos():
            _feito.discard('comandos')

    if not _price_updater_started:
        _price_updater_started = True
        asyncio.create_task(start_price_updater(bot))  # bot: alertas de preço mandam DM
        print('✅  Price updater iniciado (atualiza a cada 30min)')

    # Trava própria: on_ready roda de novo a cada reconexão, e sem isto cada
    # reconexão empilharia mais um vigia imprimindo as mesmas linhas.
    global _vigia_iniciado
    if not _vigia_iniciado:
        _vigia_iniciado = True
        asyncio.create_task(_vigia_de_saude())

# ── Sinais de saúde ───────────────────────────────────────────────────────────
# Em 04/08/2026 o bot ficou "sem responder" e não havia como saber, pelo log, se
# o comando chegava e demorava, se o laço estava travado, ou se o Discord tinha
# parado de entregar eventos — os três apareciam como log vazio. Foram precisos
# quatro deploys só pra descobrir que a resposta era a terceira (pane na API do
# Discord). Estas três linhas respondem isso de graça, sem investigação.
_eventos_recebidos = {'n': 0}


@bot.event
async def on_socket_event_type(tipo):
    _eventos_recebidos['n'] += 1


@bot.event
async def on_interaction(interaction: discord.Interaction):
    """Marca a CHEGADA do comando, antes de qualquer processamento.

    Separa "o comando não chegou" de "chegou e demorou" — duas causas com
    soluções opostas, e indistinguíveis sem este registro.
    """
    nome = getattr(interaction.command, 'name', None) or str(interaction.type)
    print(f'[interacao] {nome} de {interaction.user}', flush=True)


async def _vigia_de_saude():
    """Atraso do laço de eventos, estado do gateway e queda da API do Discord.

    O atraso é medido dormindo 1s e conferindo quanto passou de verdade: a
    diferença é o tempo que o laço ficou preso em código síncrono, que é
    exatamente o que impede o bot de responder dentro dos 3s do Discord.

    A checagem da API existe por causa de 04/08: o Discord ficou horas com a
    API fora do ar, os comandos pararam, e ninguém da guild sabia o que estava
    acontecendo — nem que o site continuava funcionando. Quatro deploys foram
    gastos procurando um bug que não existia aqui.
    """
    import time as _t

    voltas = 0
    api_caiu_em = None          # quando a queda começou (None = está de pé)
    await bot.wait_until_ready()

    while not bot.is_closed():
        t0 = _t.perf_counter()
        await asyncio.sleep(1)
        atraso = _t.perf_counter() - t0 - 1
        if atraso > 1.0:
            # Só o que importa: abaixo disso a interação ainda cabe nos 3s.
            print(f'[saude] laço travado por {atraso:.1f}s', flush=True)

        voltas += 1
        if voltas % 300 == 0:      # a cada 5 min — o bastante pra ver histórico
            print(f'[saude] gateway {bot.latency*1000:.0f}ms | '
                  f'{_eventos_recebidos["n"]} eventos desde o boot', flush=True)

        # ── Estado da API do Discord, a cada 2 minutos ────────────────────────
        # O gateway pode estar perfeito e a API caída ao mesmo tempo — foi
        # exatamente o quadro de 04/08, e foi o que me confundiu por horas.
        if voltas % 120 == 0:
            de_pe = await _api_do_discord_responde()
            if not de_pe and api_caiu_em is None:
                api_caiu_em = _t.time()
                print('[saude] API do Discord NAO responde', flush=True)
            elif de_pe and api_caiu_em is not None:
                minutos = (_t.time() - api_caiu_em) / 60
                api_caiu_em = None
                print(f'[saude] API do Discord voltou ({minutos:.0f} min fora)', flush=True)
                # Só avisa se ficou fora tempo suficiente pra alguém ter notado.
                # Oscilação de 2 minutos não merece ping no canal.
                if minutos >= 5:
                    await _avisar_discord_voltou(minutos)


async def _api_do_discord_responde() -> bool:
    """True se a API REST do Discord está respondendo.

    Usa o próprio gateway/HTTP do discord.py, então reaproveita a sessão e o
    controle de rate limit dele em vez de abrir conexão nova.
    """
    try:
        await bot.application_info()
        return True
    except Exception:
        return False   # é a resposta: quem chama escreve no log que a API caiu


async def _avisar_discord_voltou(minutos: float):
    """Avisa a guild que os comandos voltaram, e por que pararam.

    Sem isto, uma pane do Discord fica indistinguível de bot quebrado: a galera
    tenta comando, não acontece nada, e alguém abre chamado com a gente.
    """
    try:
        guild = config.get_home_guild(bot)
        if not guild:
            return
        canal_id = await database.run_db(database.get_config, 'channel_logs')
        canal = guild.get_channel(int(canal_id)) if canal_id else None
        if not canal:
            return
        embed = discord.Embed(
            title='✅ Comandos do bot voltaram',
            description=(
                f'A **API do Discord** ficou fora do ar por cerca de '
                f'**{minutos:.0f} minutos** — não foi problema do bot nem do site.\n\n'
                'Durante quedas assim, o site continua funcionando: '
                'entre em https://xnomercy.com com usuário e senha.'),
            color=cores.VERDE)
        await canal.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    except Exception as e:
        print(f'[saude] nao consegui avisar que a API voltou: {e!r}', flush=True, file=sys.stderr)


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: Exception):
    # Mensagem genérica pro usuário — o erro completo (que pode conter detalhe
    # interno tipo string de conexão dentro de uma exception encadeada) só vai
    # pro log do servidor, nunca pro Discord.
    # "Tente de novo" sozinho não serve: pode ser um /pagar_saldo que já gravou.
    msg = ('❌ Algo deu errado no meio do comando. Confira se ele já fez o que você pediu antes de tentar '
           'de novo; se continuar, avise quem cuida do bot.')
    with sem_derrubar('erro de comando: resposta'):
        if not interaction.response.is_done():
            await interaction.response.send_message(msg, ephemeral=True)
        else:
            await interaction.followup.send(msg, ephemeral=True)
    print('[ERRO] Comando: ' + str(interaction.command) + ' | Erro: ' + repr(error), file=sys.stderr)

def desligar_no_sigterm(loop, cliente):
    """Fecha a conexao com o Discord assim que o Railway mandar desligar.

    Num deploy o Railway liga a versao nova e manda SIGTERM pra antiga. Sem
    tratar o sinal, o bot antigo (processo principal do container) o ignorava e
    seguia ~16s respondendo junto com o novo: em 15/10 isso deixou o painel do
    evento 801 com "Vazio". Fechando na hora, a antiga sai antes de a nova
    terminar de conectar. Devolve False onde nao da (Windows, pra rodar local).
    """
    import signal

    def _sair():
        print('[main] SIGTERM: desligando pra versao nova assumir', flush=True)
        loop.create_task(cliente.close())
    try:
        loop.add_signal_handler(signal.SIGTERM, _sair)
        return True
    except (NotImplementedError, AttributeError, RuntimeError):
        return False


async def main():
    desligar_no_sigterm(asyncio.get_running_loop(), bot)
    async with bot:
        for cog in COGS:
            try:
                await bot.load_extension(cog)
                print('✅  Cog: ' + cog)
            except Exception as e:
                print('❌  Erro em ' + cog + ': ' + str(e), file=sys.stderr)
        # bot.start() (diferente do bot.run) NÃO liga o log do discord.py, e a
        # biblioteca põe um NullHandler: todo erro dentro de on_message sumia em
        # silêncio. Foi assim que a inscrição de um player falhava sem deixar rastro
        # (19/10/2026). WARNING pra cima: erros aparecem, o falatório do gateway não.
        discord.utils.setup_logging(level=logging.WARNING)
        await bot.start(os.getenv('TOKEN'))

if __name__ == '__main__':
    asyncio.run(main())
