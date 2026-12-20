"""
auto_purge.py — Detecta membros que sairam da guild no Albion
Checa todos com [NM] no nick a cada 6 horas via Albion API.
Remove Membro, adiciona Amigo, troca [NM] por [AMG].
"""

import cores
import asyncio
import re
import sys
import time
import unicodedata
import discord
from discord.ext import commands, tasks
import requests

import database
from discord_utils import SEM_MENCOES, alertar_financeiro
import config

ALBION_API = 'https://gameinfo.albiononline.com/api/gameinfo'
GUILD_NAME = 'XnoMercy'
ROLE_MEMBRO = 'Membro'
ROLE_AMIGO = 'Amigo'
CHECK_INTERVAL = 21600  # 6 horas

# Trava de seguranca: se a API devolver uma lista pequena demais, e quase certo
# que foi resposta incompleta/glitch da Albion, nao que a guild inteira saiu.
# Sem isso, um `[]` vindo da API rebaixava TODO MUNDO com [NM] de uma vez
# (tira cargo Membro, poe Amigo e renomeia pra [AMG]) — estrago enorme e
# chato de desfazer na mao, membro por membro.
def _sem_acento(s):
    """"Carabitó" -> "Carabito". Nome de conta do Albion e' ASCII, mas o apelido do
    Discord as vezes vem com acento — sem normalizar, a comparacao com a API falhava
    e a pessoa era rebaixada por engano."""
    if not s:
        return s
    return ''.join(c for c in unicodedata.normalize('NFD', s)
                   if unicodedata.category(c) != 'Mn')


# Quantas verificacoes CONSECUTIVAS alguem precisa aparecer como fora da guild antes
# de ser rebaixado. Com o ciclo de 6h, 2 significa ~6h de ausencia confirmada.
#
# Existe porque a API do Albion devolve resposta INCOMPLETA de vez em quando: o
# Carabit6 foi rebaixado estando na guild (verificado consultando a API na mao logo
# depois — ele estava lá, entre 99 membros). Uma resposta faltando 1 pessoa passa por
# qualquer trava de volume, entao a unica defesa real e' nao agir na primeira vez.
STRIKES_TO_PURGE = 2

MIN_MEMBERS_SANITY = 5
# Se mais de 30% dos membros checados sumirem de uma vez, tambem e' suspeito —
# A MENOS que a lista da API bata com a contagem oficial da guild (ver
# _lista_completa). Sem essa saida, uma limpeza de verdade travava o purge pra
# sempre: em 06/10 a lideranca tirou ~90 da guild de uma vez e o bot abortou
# todo ciclo ("56 de 138 seriam rebaixados — parece falha da API"), com a API
# respondendo 101 nomes pra uma guild de 97 membros oficiais.
MAX_PURGE_RATIO = 0.30


def _lista_completa(tamanho_lista, contagem_oficial):
    """A lista de membros da API veio inteira?

    Falha da API que preocupa e' a resposta PARCIAL (lista curta). A contagem
    oficial vem de outra rota (/guilds/{id}, rapida) — lista do tamanho dela
    nao e' resposta pela metade. Folga de 3 (ou 3%): as duas rotas nao
    atualizam no mesmo instante. Sem contagem, nao da pra saber: False.
    """
    if not contagem_oficial or contagem_oficial < MIN_MEMBERS_SANITY:
        return False
    return tamanho_lista >= contagem_oficial - max(3, round(contagem_oficial * 0.03))

# Quao parecido um apelido do Discord precisa ser de um nome da guild pra ser
# tratado como "e a mesma pessoa, so escreveu diferente". Calibrado contra os
# 171 membros reais em 19/08/2026: neste valor os quatro casos do log
# (BengaziN/BangziN, JhonHorse/JhonHoorse, Carlinhodmg/CarlinhoDmg,
# Carabito/Carabit6) sao reconhecidos, e nenhum nome de quem saiu de verdade e
# aproximado por engano.
SEMELHANCA_MINIMA = 0.78


def _parecido_na_guild(candidatos, membros_albion, nomes_originais):
    """Alguem na guild tem nome PARECIDO com esse apelido? Devolve o nome ou None.

    Este e o coracao da correcao de 19/08/2026. O bot comparava o apelido do
    Discord com a lista da guild e, nao achando, concluia "saiu da guild". Mas
    "nao achei" tem DUAS causas que parecem identicas:

        1. a pessoa saiu mesmo
        2. o apelido do Discord nao e' igual ao nome no Albion

    A causa 2 e' comum e PERMANENTE — e por ser permanente, o sistema de strikes
    nao protege: a pessoa leva strike todo ciclo ate ser rebaixada. Foi o que
    aconteceu, com os nomes no log provando:

        Discord "BengaziN"   ->  Albion "BangziN"
        Discord "JhonHorse"  ->  Albion "JhonHoorse"

    Os dois estavam na guild o tempo todo (conferido: a API devolve os 171
    membros e ambos estao la). Perderam o cargo por uma letra de diferenca.

    O corte foi CALIBRADO contra a guild real (171 nomes da API), nao chutado:
    0.78 acerta os quatro casos que o log registrou e nao aproxima ninguem que
    saiu de verdade. Acima de 0.80 o BengaziN/BangziN escapa (semelhanca 0.80);
    abaixo de 0.70 nao foi testado e nao vale arriscar.
    """
    import difflib
    for c in candidatos:
        perto = difflib.get_close_matches(c.lower(), membros_albion, n=1, cutoff=SEMELHANCA_MINIMA)
        if perto:
            return nomes_originais.get(perto[0], perto[0])
    return None


class AutoPurgeCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.purge_check_task.start()

    def cog_unload(self):
        self.purge_check_task.cancel()

    def _get_guild(self):
        return config.get_home_guild(self.bot)

    def _buscar(self, url, timeout, rotulo, tentativas=3):
        """GET com repetição.

        A API do Albion dá timeout com frequência a partir do Railway, e isso foi
        CONFIRMADO por medição em 16/08/2026: do PC do Oseias a mesma URL volta em
        0,42s enquanto o Railway registra ReadTimeout no mesmo minuto. É a origem
        da chamada que pesa (datacenter x residencial), não o User-Agent — essa
        hipótese foi testada e descartada, ver config.ALBION_USER_AGENT.

        A repetição não conserta bloqueio por origem, mas cobre oscilação normal
        de API pública, e uma tentativa só fazia o ciclo inteiro desistir.
        """
        ultimo = None
        for n in range(1, tentativas + 1):
            try:
                r = requests.get(url, timeout=timeout,
                                 headers={'User-Agent': config.ALBION_USER_AGENT})
                if r.ok:
                    return r.json()
                ultimo = f'HTTP {r.status_code}'
            except Exception as e:
                ultimo = repr(e)
            if n < tentativas:
                time.sleep(2 * n)          # 2s, 4s
        print(f'[auto_purge] {rotulo} falhou em {tentativas} tentativas: {ultimo}')
        return None

    def _get_albion_guild_id(self):
        """O id da guild no Albion NUNCA muda, então fica salvo no guild_config.

        Antes era buscado a cada ciclo, e essa busca era justamente a que dava
        timeout — o auto-purge desistia antes de começar, sempre, e ninguém
        percebia porque o único sinal era uma linha no log.
        """
        salvo = (database.get_config('albion_guild_id') or '').strip()
        if salvo:
            return salvo

        dados = self._buscar(ALBION_API + '/search?q=' + GUILD_NAME, config.ALBION_TIMEOUT, 'busca da guild')
        if not dados:
            return None
        for g in dados.get('guilds', []):
            # Comparação exata (sem acento/caixa): existem `xNoMercyx` e
            # `xNoMercyy` no jogo, e pegar a guild errada purgaria a guild toda.
            if g.get('Name', '').lower() == GUILD_NAME.lower():
                gid = g['Id']
                database.set_config('albion_guild_id', gid)
                print(f'[auto_purge] guild id descoberto e salvo: {gid}')
                return gid
        print(f'[auto_purge] nenhuma guild com o nome exato "{GUILD_NAME}"')
        return None

    def _get_contagem_oficial(self, guild_id):
        """MemberCount de /guilds/{id} — rota rapida (<1s), diferente da lista."""
        dados = self._buscar(f'{ALBION_API}/guilds/{guild_id}',
                             config.ALBION_TIMEOUT, 'contagem da guild')
        try:
            return int(dados.get('MemberCount')) if dados else None
        except (TypeError, ValueError):
            return None

    def _get_guild_members_albion(self, guild_id):
        # Timeout PROPRIO, maior. Esta rota leva 31-34s quando responde — com os
        # 40s gerais ela ficava na borda e estourava, e o auto_purge falhou os
        # dois ciclos dos ultimos 3 dias por causa disso. Ver o comentario em
        # config.ALBION_TIMEOUT_MEMBROS com a medicao das tres rotas.
        membros = self._buscar(f'{ALBION_API}/guilds/{guild_id}/members',
                               config.ALBION_TIMEOUT_MEMBROS,
                               'lista de membros')
        if membros is None:
            return None
        # {minusculo: nome como o jogo escreve}. O minusculo e' pra comparar; o
        # original e' pro aviso poder dizer "provavelmente e' BangziN" em vez de
        # jogar "bangzin" na cara de quem vai arrumar o apelido.
        return {m.get('Name', '').lower(): m.get('Name', '')
                for m in membros if m.get('Name')}

    def _extract_albion_nick(self, discord_member, prefixo='[NM]'):
        """Extrai o nick do Albion de um apelido "[NM] Nome". Devolve uma tupla
        (candidatos, confiavel):

          - candidatos: nomes possiveis pra comparar com a API, do mais provavel
            pro menos;
          - confiavel: False quando nao deu pra isolar um nome valido com certeza.
            Nesse caso o auto-purge NAO rebaixa — so avisa. Duvida nunca pode
            virar rebaixamento automatico.

        Muita gente decora o apelido do Discord ("[NM] BangziN 🏹", "[NM] Zarpam 🏃").
        A versao anterior devolvia tudo depois do "[NM] " cru, emoji incluso, entao
        "bangzin 🏹" era comparado com a lista da API — nunca casava, e a pessoa era
        rebaixada mesmo estando na guild (falso positivo confirmado em producao:
        BangziN, Carabito e Zarpam perderam o cargo estando na guild). Nome de conta
        do Albion nao tem emoji nem espaco, entao aqui isolamos o primeiro trecho
        que se parece com um nome de conta de verdade.
        """
        # `prefixo` existe pro /conferir_amigos poder ler apelido "[AMG] Fulano"
        # com esta MESMA logica. Duplicar o tratamento de emoji e acento aqui foi
        # o que produziu os falsos positivos do BangziN, Carabito e Zarpam — e um
        # segundo lugar com a mesma regra escrita de novo erraria de novo.
        nick = discord_member.nick or discord_member.display_name or ''
        if nick.startswith(prefixo + ' '):
            resto = nick[len(prefixo) + 1:].strip()
        elif nick.startswith(prefixo):
            resto = nick[len(prefixo):].strip()
        else:
            return None, False
        if not resto:
            return None, False

        primeiro = resto.split()[0] if resto.split() else ''

        candidatos = []
        for c in (resto, primeiro, _sem_acento(resto), _sem_acento(primeiro)):
            if c and c not in candidatos:
                candidatos.append(c)
        # Só os caracteres validos de nome de conta, do começo (pega emoji colado).
        for base in (resto, _sem_acento(resto)):
            m = re.match(r'[A-Za-z0-9_]+', base)
            if m and m.group(0) not in candidatos:
                candidatos.append(m.group(0))

        # CONFIANÇA (regra endurecida): só é confiável quando o primeiro pedaço do
        # apelido JÁ É, por inteiro, um nome de conta válido do Albion (letras,
        # números e underscore — sem acento, sem emoji, sem símbolo).
        #
        # A regra anterior era "algum candidato parece um nome válido", e isso era
        # fraco demais: com o apelido "[NM] Carabitó", o recorte "Carabit" parece um
        # nome válido, então o bot se dava por confiante e rebaixava — mesmo o nome
        # real dele podendo ser "Carabito"/"Carabit6". Parecer um nome válido não é
        # o mesmo que SER o nome da pessoa. Se houver qualquer caractere estranho no
        # nome, agora preferimos avisar a liderança em vez de mexer no cargo.
        confiavel = bool(re.fullmatch(r'[A-Za-z0-9_]{3,16}', primeiro))
        return candidatos, confiavel

    async def _avisar_parado(self, motivo):
        """Avisa a liderança quando o auto-purge para de rodar.

        Ficou meses caído sem ninguém saber: o único sinal era uma linha no log
        que ninguém lê. Enquanto está parado, quem sai da guild no jogo mantém o
        cargo de Membro no Discord indefinidamente.

        Avisa na 3ª falha seguida (não na 1ª — a API do Albion oscila e um
        alerta a cada oscilação vira ruído que se aprende a ignorar).
        """
        self._falhas = getattr(self, '_falhas', 0) + 1
        print(f'[auto_purge] parado ({self._falhas}x seguidas): {motivo}')
        if self._falhas != 3:
            return
        guild = self._get_guild()
        if guild:
            await alertar_financeiro(
                guild, '⚠️ Auto-purge parado',
                f'Não rodou nas últimas {self._falhas} tentativas: {motivo}.\n\n'
                'Enquanto isso, quem sai da guild no Albion continua com o cargo '
                'de **Membro** no Discord.')

    @tasks.loop(seconds=CHECK_INTERVAL)
    async def purge_check_task(self):
        try:
            # run_in_executor: requests.get e' SINCRONO. Chamado direto aqui, ele
            # congelava o bot INTEIRO (nenhum comando respondia, ninguem conseguia
            # entrar em slot de evento) por ate 15-20s a cada ciclo — e isso nao e'
            # teorico: o log de producao ja mostrou "Read timed out (read timeout=15)"
            # exatamente aqui.
            loop = asyncio.get_event_loop()
            guild_id = await loop.run_in_executor(None, self._get_albion_guild_id)
            if not guild_id:
                await self._avisar_parado('nao consegui descobrir o id da guild')
                return

            # {minusculo: nome original}. O `in` continua funcionando igual
            # (dict testa a chave), e o original serve pro aviso de apelido
            # divergente dizer o nome como o jogo escreve.
            nomes_albion = await loop.run_in_executor(
                None, self._get_guild_members_albion, guild_id)
            if nomes_albion is None:
                await self._avisar_parado('a API do Albion nao respondeu')
                return
            albion_members = nomes_albion

            self._falhas = 0

            # Resposta vazia/curta demais = glitch da API, nao guild dissolvida.
            if len(albion_members) < MIN_MEMBERS_SANITY:
                print(f'[auto_purge] ABORTADO: API devolveu so {len(albion_members)} membro(s) — '
                      f'resposta suspeita, nada foi alterado.')
                return

            discord_guild = self._get_guild()
            if not discord_guild:
                return

            membro_role = discord.utils.get(discord_guild.roles, name=ROLE_MEMBRO)
            amigo_role = discord.utils.get(discord_guild.roles, name=ROLE_AMIGO)

            if not membro_role:
                print('[auto_purge] Role Membro nao encontrada')
                return
            if not amigo_role:
                print(f'[auto_purge] Role {ROLE_AMIGO} nao encontrada — crie no Discord')
                return

            # 1a passada: so DECIDE quem sairia, sem alterar nada ainda. Isso
            # permite abortar tudo se o resultado parecer um falso positivo em
            # massa (ver MAX_PURGE_RATIO) antes de mexer no cargo de alguem.
            to_purge = []
            cands_de = {}   # member.id -> todos os candidatos do apelido (ver a confirmação)
            checked = 0
            nao_verificaveis = []
            apelidos_divergentes = []   # apelido != nome no Albion

            for member in discord_guild.members:
                if member.bot:
                    continue
                if membro_role not in member.roles:
                    continue

                candidatos, confiavel = self._extract_albion_nick(member)
                if not candidatos:
                    continue

                checked += 1

                # Ainda esta na guild? Testa todos os candidatos (cru, sem emoji, etc).
                if any(c.lower() in albion_members for c in candidatos):
                    await database.run_db(database.purge_strike_clear, str(member.id))
                    continue

                # Nenhum candidato casou. Se o apelido nao permite isolar um nome de
                # conta plausivel, NAO rebaixa: apelido decorado nao e' prova de que a
                # pessoa saiu da guild. Só avisa pra liderança arrumar o apelido.
                if not confiavel:
                    nao_verificaveis.append((member, candidatos[0]))
                    continue

                # Tem alguem na guild com nome PARECIDO? Entao quase certamente e'
                # o apelido do Discord que esta diferente do nome no Albion, nao
                # saida da guild. Rebaixar aqui e' o erro que vinha acontecendo:
                #
                #   Discord "BengaziN"   ->  Albion "BangziN"
                #   Discord "JhonHorse"  ->  Albion "JhonHoorse"
                #
                # Os dois estavam na guild e perderam o cargo por uma letra. E o
                # sistema de strikes nao ajudava: divergencia de apelido e'
                # PERMANENTE, entao a pessoa levava strike todo ciclo ate cair.
                parecido = _parecido_na_guild(candidatos, albion_members, nomes_albion)
                if parecido:
                    await database.run_db(database.purge_strike_clear, str(member.id))
                    apelidos_divergentes.append((member, candidatos[0], parecido))
                    continue

                # Confirmacao em multiplas verificacoes: a API do Albion as vezes
                # devolve lista incompleta, e agir na primeira observacao ja rebaixou
                # gente que estava na guild. So entra na fila apos STRIKES_TO_PURGE.
                # run_db: este loop percorre TODOS os membros da guild (99+). Chamada
                # sincrona aqui trava o event loop por ~1 round-trip de banco por
                # membro — vários segundos de bot mudo por ciclo. Mesma familia do
                # congelamento de 15-20s do requests.get que ja corrigimos aqui.
                strikes = await database.run_db(database.purge_strike_add, str(member.id), candidatos[0])
                if strikes < STRIKES_TO_PURGE:
                    print(f'[auto_purge] {candidatos[0]}: ausente na API '
                          f'({strikes}/{STRIKES_TO_PURGE}) — aguardando confirmacao')
                    continue

                to_purge.append((member, candidatos[0]))
                cands_de[member.id] = candidatos

            em_massa = checked and len(to_purge) > max(MIN_MEMBERS_SANITY, checked * MAX_PURGE_RATIO)
            if em_massa:
                oficial = await loop.run_in_executor(None, self._get_contagem_oficial, guild_id)
                if _lista_completa(len(albion_members), oficial):
                    print(f'[auto_purge] saida em massa CONFIRMADA: {len(to_purge)} de {checked} '
                          f'— a lista da API tem {len(albion_members)} nomes e a guild tem '
                          f'{oficial} membros oficialmente, entao a lista veio inteira.')
                else:
                    detalhe = (f'a lista veio com {len(albion_members)} nomes, mas a guild tem '
                               f'{oficial} membros oficialmente' if oficial
                               else 'nao deu pra conferir a contagem oficial da guild')
                    print(f'[auto_purge] ABORTADO: {len(to_purge)} de {checked} membros seriam '
                          f'rebaixados de uma vez e {detalhe} — parece falha da API, nao '
                          f'saida real. Nada foi alterado.')
                    try:
                        ch_id = await database.run_db(database.get_config, 'channel_logs')
                        if ch_id:
                            ch = discord_guild.get_channel(int(ch_id))
                            if ch:
                                await ch.send(
                                    f'⚠️ **Auto-Purge abortado por seguranca:** a API do Albion indicou que '
                                    f'**{len(to_purge)} de {checked}** membros teriam saido da guild de uma vez, '
                                    f'e {detalhe}. Isso quase sempre e falha da API, entao nenhum cargo foi '
                                    f'alterado — o proximo ciclo confere de novo.',
                                    allowed_mentions=SEM_MENCOES)
                    except Exception:
                        pass
                    return

            # Avisa (sem rebaixar) quem tem apelido que nao dá pra conferir. Antes
            # esses casos eram rebaixados por engano; agora ficam visíveis pra
            # liderança corrigir o apelido em vez de sumirem em silêncio.
            if nao_verificaveis:
                print(f'[auto_purge] {len(nao_verificaveis)} apelido(s) nao verificavel(is) — nada alterado')
                try:
                    ch_id = await database.run_db(database.get_config, 'channel_logs')
                    if ch_id:
                        ch = discord_guild.get_channel(int(ch_id))
                        if ch:
                            lista = ', '.join(m.mention for m, _ in nao_verificaveis[:15])
                            await ch.send(
                                f'ℹ️ **Auto-Purge:** nao deu pra conferir na API do Albion o apelido de '
                                f'{lista}. **Nenhum cargo foi alterado.** O apelido precisa ser '
                                f'`[NM] NomeDaConta` — emoji ou texto extra depois do nome impede a '
                                f'conferencia (nome de conta do Albion nao tem emoji nem espaco).',
                                allowed_mentions=SEM_MENCOES)
                except Exception:
                    pass

            # Apelido do Discord diferente do nome no Albion. NAO e' saida da
            # guild — a pessoa esta la, so escreveu o nome diferente. Antes isso
            # virava rebaixamento, e como a divergencia e' permanente, a pessoa
            # caia todo ciclo. Agora vira uma lista de "arrume o apelido", com o
            # nome certo do lado pra ninguem precisar procurar.
            if apelidos_divergentes:
                for m, escrito, real in apelidos_divergentes:
                    print(f'[auto_purge] apelido divergente: "{escrito}" no Discord '
                          f'x "{real}" no Albion — cargo MANTIDO')
                try:
                    ch_id = await database.run_db(database.get_config, 'channel_logs')
                    ch = discord_guild.get_channel(int(ch_id)) if ch_id else None
                    if ch:
                        quebra = chr(10)
                        linhas_aviso = quebra.join(
                            f'• {m.mention} — apelido diz **{escrito}**, na guild e **{real}**'
                            for m, escrito, real in apelidos_divergentes[:15])
                        sobra = len(apelidos_divergentes) - 15
                        rodape = (f'{quebra}_e mais {sobra}_' if sobra > 0 else '')
                        await ch.send(
                            'ℹ️ **Apelidos pra arrumar** — estas pessoas ESTAO na '
                            'guild, mas o apelido do Discord nao bate com o nome do '
                            'Albion. **Nenhum cargo foi alterado.**'
                            + quebra + quebra + linhas_aviso + rodape + quebra + quebra
                            + 'Ajustando o apelido, o auto-purge volta a conferir sozinho.',
                            allowed_mentions=SEM_MENCOES)
                except Exception as e:
                    print(f'[auto_purge] nao consegui avisar sobre apelidos: {e!r}', file=sys.stderr)

            # ── CONFIRMAÇÃO AO VIVO, ANTES DE MEXER EM CARGO ────────────────────
            # Pedido do Oseias em 06/09: "pode rebaixar, mas deve confirmar se
            # estamos tendo contato direto com a API".
            #
            # A lista que decidiu isto foi buscada lá em cima, no começo do ciclo.
            # Entre aquela busca e este ponto passaram os strikes, as consultas ao
            # banco e a montagem dos avisos — e a decisão é irreversível pra quem
            # está do outro lado: perde cargo e nick. Então antes de aplicar, busca
            # DE NOVO e confere.
            #
            # É o que faltava explicar o ViKiNhO25 e o gomesxpl: os dois batiam
            # EXATAMENTE com o nome na API e mesmo assim foram rebaixados em 17/08.
            # A semelhança de apelido não explica esses dois — resposta parcial da
            # API explica, e é o único caminho que sobrou. Esta segunda busca
            # fecha essa porta sem precisar provar qual foi.
            #
            # Três desfechos, e nenhum deles rebaixa na dúvida:
            #   API não responde  -> não rebaixa ninguém, tenta no próximo ciclo
            #   resposta curta    -> idem (mesma trava de sanidade da 1ª busca)
            #   pessoa reapareceu -> tira da fila e ZERA o strike dela
            if to_purge:
                print(f'[auto_purge] confirmando com a API antes de rebaixar '
                      f'{len(to_purge)} pessoa(s)...')
                confirmacao = await loop.run_in_executor(
                    None, self._get_guild_members_albion, guild_id)
                if confirmacao is None or len(confirmacao) < MIN_MEMBERS_SANITY:
                    motivo = ('a API nao respondeu' if confirmacao is None
                              else f'a API devolveu so {len(confirmacao)} membro(s)')
                    print(f'[auto_purge] ABORTADO na confirmacao: {motivo}. '
                          f'Nenhum cargo alterado — os strikes ficam e o proximo '
                          f'ciclo tenta de novo.')
                    try:
                        ch_id = await database.run_db(database.get_config, 'channel_logs')
                        ch = discord_guild.get_channel(int(ch_id)) if ch_id else None
                        if ch:
                            await ch.send(
                                f'⚠️ **Auto-Purge nao rebaixou ninguem:** ia rebaixar '
                                f'**{len(to_purge)}** pessoa(s), mas na hora de confirmar '
                                f'{motivo}. Nada foi alterado — o proximo ciclo confere de novo.',
                                allowed_mentions=SEM_MENCOES)
                    except Exception as e:
                        print(f'[auto_purge] nao consegui avisar sobre a confirmacao: {e!r}', file=sys.stderr)
                    return

                # Quem reapareceu na segunda busca NÃO sai da fila em silêncio: é
                # sinal de que a primeira resposta veio incompleta, e isso precisa
                # ficar registrado pra a gente saber com que frequência acontece.
                # Confere TODOS os candidatos, como a 1a passada. Antes só o
                # primeiro (o apelido inteiro, ex. "Fulano 🏹"), que nunca casa
                # com a API — quem reaparecia era rebaixado mesmo assim (B-07).
                def reapareceu(m, n):
                    return any(c.lower() in confirmacao for c in cands_de.get(m.id, [n]))
                sobreviventes = [(m, n) for m, n in to_purge if reapareceu(m, n)]
                if sobreviventes:
                    for m, n in sobreviventes:
                        print(f'[auto_purge] {n} REAPARECEU na confirmacao — a 1a busca '
                              f'veio incompleta. Nao rebaixado, strike zerado.')
                        await database.run_db(database.purge_strike_clear, str(m.id))
                    nomes = ', '.join(n for _, n in sobreviventes)
                    to_purge = [(m, n) for m, n in to_purge if not reapareceu(m, n)]
                    try:
                        ch_id = await database.run_db(database.get_config, 'channel_logs')
                        ch = discord_guild.get_channel(int(ch_id)) if ch_id else None
                        if ch:
                            await ch.send(
                                f'ℹ️ **Auto-Purge:** {len(sobreviventes)} pessoa(s) '
                                f'reapareceram na confirmacao e NAO foram rebaixadas '
                                f'({nomes}). A primeira consulta a API veio incompleta.',
                                allowed_mentions=SEM_MENCOES)
                    except Exception as e:
                        print(f'[auto_purge] nao consegui avisar sobre reaparecidos: {e!r}', file=sys.stderr)

                if not to_purge:
                    print('[auto_purge] todos reapareceram na confirmacao — nada a fazer')

            changed = []

            for member, albion_nick in to_purge:
                # Saiu da guild: remove Membro, adiciona Amigo, troca [NM] por [AMG]
                try:
                    await member.remove_roles(membro_role, reason='Auto-purge: saiu da guild no Albion')
                    await member.add_roles(amigo_role, reason='Auto-purge: saiu da guild no Albion')

                    # Troca [NM] por [AMG] no nick
                    # O nome limpo (só letras/números, como no Albion) em vez do
                    # apelido cru: "[AMG] Fulano 🏹" levava o emoji junto.
                    limpo = next((c for c in reversed(cands_de.get(member.id, []))
                                  if re.fullmatch(r'[A-Za-z0-9_]+', c)), albion_nick)
                    new_nick = ('[AMG] ' + limpo)[:32]
                    try:
                        await member.edit(nick=new_nick, reason='Auto-purge: saiu da guild')
                    except discord.Forbidden:
                        pass

                    changed.append({
                        'discord': member,
                        'albion_nick': albion_nick,
                    })
                    print(f'[auto_purge] {albion_nick} -> Membro removido, Amigo adicionado, nick [AMG]')
                except discord.Forbidden:
                    print(f'[auto_purge] Sem permissao para alterar {member.display_name}')
                except Exception as e:
                    print(f'[auto_purge] Erro ao alterar {member.display_name}: {e}', file=sys.stderr)

            if not changed:
                print(f'[auto_purge] Todos ok ({checked} com [NM] checados)')
                return

            # Posta aviso
            ch_id = await database.run_db(database.get_config, 'channel_saidas_membros')
            if not ch_id:
                ch_id = await database.run_db(database.get_config, 'channel_logs')
            if not ch_id:
                return

            channel = discord_guild.get_channel(int(ch_id))
            if not channel:
                return

            embed = discord.Embed(
                title='Auto-Purge — Cargos atualizados',
                description=f'**{len(changed)}** membro(s) sairam da guild no Albion Online.\n**Membro** removido, **Amigo** adicionado, nick **[NM] → [AMG]**.',
                color=cores.AMBAR
            )

            for item in changed[:15]:
                m = item['discord']
                embed.add_field(
                    name=item['albion_nick'],
                    value=f'{m.mention}\n[NM] → [AMG]',
                    inline=True
                )

            if len(changed) > 15:
                embed.add_field(name='...', value=f'E mais {len(changed) - 15}', inline=False)

            embed.set_footer(text='XnoMercy Auto-Purge | Verificacao a cada 6h')
            await channel.send(embed=embed)

        except Exception as e:
            print(f'[auto_purge] Erro: {e}', file=sys.stderr)

    @purge_check_task.before_loop
    async def before_purge(self):
        await self.bot.wait_until_ready()

    @discord.app_commands.command(
        name='quem_e',
        description='[LÍDER] Descobre quem é um Discord ID solto (nome, saldo, histórico).')
    @discord.app_commands.describe(discord_id='O ID numérico (18-19 dígitos)')
    async def quem_e(self, interaction: discord.Interaction, discord_id: str):
        """Um id aparece sozinho em auditoria e não há de onde tirar o nome: quem
        saiu do Discord some da API, e o snowflake só entrega a data de criação da
        conta. Mas o nome ficou GRAVADO nas nossas tabelas na hora em que a ação
        aconteceu — este comando varre todas.
        """
        import permissions
        if not permissions.is_financial(interaction.user):
            await interaction.response.send_message(
                '❌ Apenas Líder ou Vice Líder.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)

        did = ''.join(ch for ch in discord_id if ch.isdigit())
        if not (17 <= len(did) <= 20):
            await interaction.followup.send(
                f'❌ `{discord_id}` não parece um Discord ID (esperado 17 a 20 dígitos).',
                ephemeral=True)
            return

        n = chr(10)
        partes = [f'**ID `{did}`**']

        # Data de criação: sai do próprio número, sem consultar nada. É o único
        # dado que existe mesmo quando a conta sumiu de tudo.
        try:
            from datetime import datetime, timezone
            criado = datetime.fromtimestamp(((int(did) >> 22) + 1420070400000) / 1000,
                                            tz=timezone.utc)
            partes.append(f'Conta criada em **{criado:%d/%m/%Y}** '
                          f'(vem do próprio ID, não do banco).')
        except Exception:
            pass

        # No servidor agora?
        membro = interaction.guild.get_member(int(did))
        if membro:
            partes.append(f'Está no servidor: {membro.mention} — '
                          f'apelido **{membro.display_name}**')
        else:
            partes.append('_Não está no servidor hoje._')

        dados = await database.run_db(database.rastrear_discord_id, did)
        if dados is None:
            await interaction.followup.send(
                f'{n.join(partes)}{n}{n}❌ Não consegui ler o banco agora.',
                ephemeral=True)
            return

        if dados['nomes']:
            partes.append(f'{n}**Nome(s) gravado(s) no nosso banco:** '
                          + ', '.join(f'`{x}`' for x in dados['nomes']))
        if dados['fontes']:
            partes.append(f'{n}**Onde aparece:**')
            for tabela, linhas in dados['fontes'].items():
                resumo = '; '.join(str(tuple(r)) for r in linhas[:3])
                partes.append(f'• `{tabela}` — {resumo[:160]}')
        else:
            # Distinguir "não achei" de "não olhei" é o ponto: se o banco não tem
            # nada, essa pessoa nunca interagiu com o bot, e isso é uma resposta.
            partes.append(f'{n}Nenhum registro no banco. Esse ID nunca movimentou '
                          f'prata, entrou em evento nem abriu ticket aqui.')

        from discord_utils import cortar, enviar_embed, LIM_DESCRICAO
        embed = discord.Embed(title='Rastreando Discord ID',
                              description=cortar(n.join(partes), LIM_DESCRICAO),
                              color=cores.OURO)
        await enviar_embed(interaction.followup, embed, rotulo='quem_e', ephemeral=True)

    @discord.app_commands.command(
        name='conferir_amigos',
        description='[LÍDER] Quem está como Amigo mas VOLTOU pra guild no Albion.')
    async def conferir_amigos(self, interaction: discord.Interaction):
        """Responde a pergunta "tem alguem como Amigo que eu preciso corrigir?".

        O auto-purge so olha quem tem [NM]: quem ja foi rebaixado pra Amigo sai
        do radar dele pra sempre. Entao quem foi rebaixado por engano — ou quem
        saiu e VOLTOU pra guild depois — fica preso como Amigo sem nada avisar.

        Este comando olha o outro lado: pega todo mundo com o cargo Amigo e
        confere contra a lista da guild no Albion.
        """
        import permissions
        if not permissions.is_financial(interaction.user):
            await interaction.response.send_message(
                '❌ Apenas Líder ou Vice Líder.', ephemeral=True)
            return

        # A rota de membros leva 31-34s. Deferir da 15 minutos; sem isso o
        # Discord desiste em 3.
        await interaction.response.defer(ephemeral=True)

        loop = asyncio.get_event_loop()
        guild_id = await loop.run_in_executor(None, self._get_albion_guild_id)
        if not guild_id:
            await interaction.followup.send(
                '❌ Não descobri o id da guild no Albion.', ephemeral=True)
            return
        nomes_albion = await loop.run_in_executor(
            None, self._get_guild_members_albion, guild_id)
        if nomes_albion is None or len(nomes_albion) < MIN_MEMBERS_SANITY:
            # Mesma regra do ciclo automático: sem lista confiável não se afirma
            # nada. Dizer "ninguém precisa voltar" com a API fora seria pior que
            # não responder — é a resposta que a pessoa quer ouvir, e errada.
            await interaction.followup.send(
                '❌ A API do Albion não respondeu (ou devolveu lista curta demais). '
                'Não dá pra afirmar nada sobre quem voltou — tente daqui a pouco.',
                ephemeral=True)
            return

        guild = interaction.guild
        amigo_role = discord.utils.get(guild.roles, name=ROLE_AMIGO)
        if not amigo_role:
            await interaction.followup.send(
                f'❌ Não achei o cargo **{ROLE_AMIGO}** neste servidor.', ephemeral=True)
            return

        exatos, parecidos, fora, sem_tag = [], [], [], []
        for m in amigo_role.members:
            if m.bot:
                continue
            candidatos, _ = self._extract_albion_nick(m, prefixo='[AMG]')
            if not candidatos:
                sem_tag.append(m)
                continue
            achou = next((c for c in candidatos if c.lower() in nomes_albion), None)
            if achou:
                exatos.append((m, nomes_albion[achou.lower()]))
                continue
            perto = _parecido_na_guild(candidatos, nomes_albion, nomes_albion)
            if perto:
                parecidos.append((m, candidatos[0], perto))
            else:
                fora.append(m)

        n = chr(10)
        partes = [f'**{len(amigo_role.members)}** com o cargo {ROLE_AMIGO}, '
                  f'conferidos contra **{len(nomes_albion)}** membros da guild.']

        if exatos:
            partes.append(
                f'{n}✅ **{len(exatos)} VOLTOU pra guild — devolva Membro e [NM]:**{n}'
                + n.join(f'• {m.mention} — `{nome}`' for m, nome in exatos[:20]))
        if parecidos:
            # Separado dos exatos de propósito: aqui o apelido NÃO bate, então
            # além do cargo é o nick que precisa de conserto — e é justamente
            # esse caso que fazia a pessoa ser rebaixada de novo no ciclo seguinte.
            partes.append(
                f'{n}⚠️ **{len(parecidos)} na guild com apelido DIFERENTE — '
                f'corrija o nick também:**{n}'
                + n.join(f'• {m.mention} — apelido diz `{esc}`, na guild é `{real}`'
                         for m, esc, real in parecidos[:20]))
        if sem_tag:
            partes.append(
                f'{n}❔ **{len(sem_tag)} sem `[AMG]` no apelido — não deu pra conferir:**{n}'
                + n.join(f'• {m.mention}' for m in sem_tag[:10]))
        if not exatos and not parecidos:
            partes.append(f'{n}Ninguém pra corrigir: os {len(fora)} conferíveis '
                          f'realmente não estão na guild.')
        else:
            partes.append(f'{n}_Os outros {len(fora)} realmente não estão na guild._')

        from discord_utils import cortar, LIM_DESCRICAO
        embed = discord.Embed(
            title='Amigos que voltaram pra guild',
            description=cortar(n.join(partes), LIM_DESCRICAO),
            color=cores.OURO)
        from discord_utils import enviar_embed
        # Botão "corrigir" só pros que batem EXATO com o nome da guild. Os de
        # apelido parecido continuam à mão: lá o apelido também está errado, e
        # adivinhar o nick certo pode virar outra pessoa.
        view = None
        membro_role = discord.utils.get(guild.roles, name=ROLE_MEMBRO)
        if exatos and membro_role:
            view = CorrigirAmigosView(exatos, interaction.user.id, membro_role, amigo_role)
        await enviar_embed(interaction.followup, embed,
                           rotulo='conferir_amigos', ephemeral=True,
                           **({'view': view} if view else {}))


class CorrigirAmigosView(discord.ui.View):
    """Devolve Membro e [NM] a quem está como Amigo mas está na guild.

    Em 07/10 isso foi feito à mão em 16 pessoas depois de uma limpeza grande.
    Só quem rodou o comando aperta; cada um é conferido de novo na hora (pode
    ter mudado entre a lista e o clique)."""

    def __init__(self, alvos, autor_id, membro_role, amigo_role):
        super().__init__(timeout=600)
        self.alvos, self.autor_id = alvos, autor_id
        self.membro_role, self.amigo_role = membro_role, amigo_role
        self.corrigir.label = f'Corrigir os {len(alvos)}'

    @discord.ui.button(label='Corrigir', style=discord.ButtonStyle.success)
    async def corrigir(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.autor_id:
            await interaction.response.send_message('❌ Só quem rodou o comando pode corrigir.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        feitos, erros = [], []
        for m, nome in self.alvos:
            try:
                if self.amigo_role in m.roles:
                    await m.remove_roles(self.amigo_role, reason='Conferir amigos: está na guild no Albion')
                if self.membro_role not in m.roles:
                    await m.add_roles(self.membro_role, reason='Conferir amigos: está na guild no Albion')
                try:
                    await m.edit(nick=('[NM] ' + nome)[:32], reason='Conferir amigos')
                except discord.Forbidden:
                    pass   # dono do servidor / cargo acima do bot: cargo já foi
                feitos.append(nome)
            except Exception as e:
                erros.append(f'{nome} ({type(e).__name__})')
        button.disabled = True
        try:
            await interaction.edit_original_response(view=self)
        except Exception:
            pass
        msg = f'✅ Corrigidos: {len(feitos)}' + (f' · ❌ falharam: {", ".join(erros)}' if erros else '')
        print(f'[conferir_amigos] {msg} — por {interaction.user}')
        await interaction.followup.send(msg, ephemeral=True)


async def setup(bot):
    await bot.add_cog(AutoPurgeCog(bot))
