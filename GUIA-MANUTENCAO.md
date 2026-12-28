# Guia de manutenção — XnoMercy

Atualizado em 28/12/2026. Comandos para o Git Bash do Windows.

**Algo quebrou agora?** Vá direto ao roteiro:

- [O bot caiu](#o-bot-caiu)
- [O site caiu](#o-site-caiu)
- [Preciso trocar uma senha ou token](#trocar-uma-senha-ou-token)
- [O TeamSpeak não conecta](#o-teamspeak-não-conecta)
- [O app não atualiza](#o-app-não-atualiza)
- [Advertência ou cargo errado](#advertências-e-auto-purge)
- [O teste do GitHub ficou vermelho](#o-teste-do-github-ficou-vermelho)
- [Perdi o banco](#restaurar-o-backup)

## Onde fica cada coisa

| Parte | Pasta | Branch | Como publica |
|---|---|---|---|
| Bot | `BOT XNOMERCY CLAUDE` | `main` | `git push` (Railway publica sozinho) |
| Site | `SITE XNOMERCY CLAUDE` | `main` | `git push` (Railway publica sozinho) |
| App | `APP XNOMERCY CLAUDE/XnomercyApp` | `master` | `publicar-release.ps1` |

No Railway os serviços se chamam `Xnomercy-BOT` e `xnomercy-site`. Os dois usam o mesmo banco.

**Quem avisa quando algo cai:** o bot vigia o site e o site vigia o bot. O dono do servidor recebe uma DM quando o site falha 3 vezes seguidas (uns 3 minutos) ou quando o bot fica mais de 5 minutos sem sinal, e outra quando volta. Se os dois caírem juntos, ninguém avisa: olhe o painel do Railway.

## Antes de publicar

1. **Teste.** Dentro da pasta do bot e depois na do site:

   ```bash
   sh rodar_testes.sh
   ```

   Rode também, sempre, o teste com Postgres (abaixo), e não só quando mexer em banco: só ele pega a falta da trava de saldo ou do limite do confisco. Com o CI no GitHub, as duas baterias rodam sozinhas a cada push para o `main`.
2. **Bot: confira se não há mensagem em massa saindo.** Reiniciar o bot no meio corta o envio, e ele não continua depois. Rode isto dentro da pasta do site e veja se há um envio em andamento:

   ```bash
   railway logs --service Xnomercy-BOT
   ```

   Procure por `[broadcast]`. Se estiver enviando, espere terminar.
3. **Publique o site antes do bot** quando a mudança envolver os dois.
4. **Depois do push, olhe os logs por uns minutos.** Teste verde não prova que subiu.
5. **App: o PC precisa do SDK do .NET 10 e do `vpk` na mesma versão do Velopack do app.** O `publicar-release.ps1` confere os dois antes de começar. Se faltar algum, ele para sem publicar nada e diz o que instalar.

**Nunca atualize dependência sem fixar a versão.** Em 29/10 o `scramp` subiu sozinho para 1.5.0 e derrubou o site por 5 minutos com todos os testes passando. Mantenha `pg8000==1.31.5` e `scramp==1.4.10`, salvo teste com o Postgres.

## Se algo cair

Vale para o bot e para o site:

1. Veja o que subiu por último. Rode dentro da pasta do site:

   ```bash
   railway deployment list
   ```

2. Veja o erro:

   ```bash
   railway logs --service xnomercy-site
   ```

   Troque por `Xnomercy-BOT` se o problema for no bot.
3. **Caiu logo depois de um deploy:** no painel do Railway, abra o deploy anterior que funcionava e use "Redeploy". Depois corrija com calma.
4. **Erro de conexão ou login no banco em tudo:** suspeite primeiro de versão de dependência (`pg8000`, `scramp`) e do Postgres no painel.
5. **"Não funcionou e não deu erro":** procure um `except` que devolve valor plausível (lista vazia, zero). Foi a causa mais comum nestes projetos.

Nunca cole `DATABASE_URL`, token do bot, webhook, client secret ou `SECRET_KEY` em chat ou print.

### O bot caiu

O bot escreve uma linha `[saude]` no log a cada 5 minutos. O que aparece no log diz o que fazer:

| No log | O que é | O que fazer |
|---|---|---|
| `[saude] API do Discord NAO responde` | O Discord está fora | Esperar. O bot volta sozinho e avisa |
| `Improper token` ou `LoginFailure` | O token foi trocado ou apagado | [Trocar o token](#trocar-uma-senha-ou-token) nos dois serviços |
| `PrivilegedIntentsRequired` | As permissões especiais foram desligadas | Discord Developer Portal → Bot → ligar "Server Members" e "Message Content" |
| Erro logo depois de um deploy | A mudança quebrou | "Redeploy" do deploy anterior |
| Nenhuma linha `[saude]` há mais de 5 minutos | O serviço parou | Railway → `Xnomercy-BOT` → "Restart" |

Quando ele voltar, confira se havia uma mensagem em massa saindo: ela não continua sozinha.

### O site caiu

| O que aparece | O que é | O que fazer |
|---|---|---|
| Nenhuma página abre | O serviço não subiu | Ver o log e usar "Redeploy" no deploy anterior |
| `SECRET_KEY não configurada` no log | A variável sumiu | Criar de novo no Railway (veja [abaixo](#trocar-uma-senha-ou-token)) |
| "Erro ao autenticar." no login | O client secret não bate | Conferir `DISCORD_CLIENT_SECRET` |
| "O Discord não respondeu a tempo" sempre, para todo mundo | O site está com um token do bot antigo | Conferir `BOT_TOKEN` |
| Páginas abrem, mas os números dizem "indisponível" | O banco não responde | Ver o Postgres no painel |
| O mercado diz que a fonte de preços está fora | O Albion Data está fora | Esperar. O site mostra os preços guardados |
| Item novo do jogo não aparece no site | A lista de itens se renova sozinha a cada 7 dias | Procurar `[items]` no log. "Recarga concluida" = renovou. Erro = ele tenta de novo em 6 horas |
| Abre para uns e não para outros | Domínio | Conferir o DNS no Cloudflare |

## Trocar uma senha ou token

**Vazou?** Troque primeiro e investigue depois.

1. Escolha uma hora sem CTA e sem mensagem em massa saindo: a troca reinicia o serviço.
2. Gere o valor novo no lugar da tabela.
3. No Railway, abra o serviço → **Variables**, cole e confirme em **Deploy**. Enquanto você não confirma, vale o antigo.
4. Veja o log dos dois serviços. Teste um comando do bot e entre no site.

| O que trocar | Onde gerar | Onde colar | O que acontece |
|---|---|---|---|
| Token do bot | Discord Developer Portal → Bot → Reset Token | `TOKEN` no bot **e** `BOT_TOKEN` no site | O antigo para na hora. Até colar nos dois, o bot fica fora e ninguém entra no site |
| Client secret | Discord Developer Portal → OAuth2 → Reset Secret | `DISCORD_CLIENT_SECRET` no site | "Entrar com Discord" falha até colar |
| `SECRET_KEY` | comando abaixo | `SECRET_KEY` no site | Todo mundo precisa entrar de novo, no site e no app |
| Senha do banco | painel do Postgres no Railway | `DATABASE_URL` no bot **e** no site | Os dois param até valer a nova. Rode `/backup_agora` antes |

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

## O TeamSpeak não conecta

O endereço da guild é um atalho no Cloudflare que aponta para um túnel. Se o túnel mudar de porta, o atalho para de funcionar, mesmo com o servidor ligado.

1. No Railway, confira se o serviço do TeamSpeak está ligado. O servidor sobe sozinho quando o serviço reinicia.
2. No site do túnel, veja o endereço e a porta atuais.
3. Tente conectar direto por esse endereço e porta. Conectou? O problema é só o atalho.
4. No Cloudflare, abra o DNS do domínio e edite o registro **SRV** que começa com `_ts3._udp`: troque o destino e a porta.
5. Espere alguns minutos e teste pelo endereço da guild.

Os endereços ficam no cofre do Obsidian, na nota **Pendências XnoMercy**, e não aqui: este arquivo é público.

## O app não atualiza

O app procura versão nova quando abre e de hora em hora. Ele baixa em segundo plano e mostra uma faixa com o botão "Reiniciar e atualizar". Quem não clica recebe a versão nova na próxima vez que abrir o app.

1. **Feche de verdade e abra de novo.** O X só esconde o app: clique com o botão direito no ícone perto do relógio e escolha "Sair".
2. **Continua na antiga?** Espere um minuto, feche de verdade e abra outra vez: na primeira ele baixa, na segunda ele troca.
3. **Nada ainda?** Abra o `update_check.log`, na pasta dos dados (abaixo). Cada linha é um erro: sem internet, GitHub fora ou bloqueado.
4. **Última saída: baixar o instalador no site e rodar por cima, sem desinstalar antes.**

   > ⚠️ **Na versão 1.1.14 ou anterior, desinstalar apaga os dados da pessoa:** baús, sessões, mapas, lutas, mortes, energia ainda não enviada e o login. Rodar por cima o instalador de uma versão até a 1.1.14 também apaga.

   Antes de rodar qualquer instalador por cima da 1.1.14 ou anterior, feche o app e copie os arquivos `.json` da pasta dos dados para outro lugar. O instalador da 1.1.15 em diante traz os dados sozinho e só pede o login de novo. Se eles não aparecerem, feche o app e ponha a cópia na pasta nova.

**Onde ficam os dados da pessoa:**

- Da 1.1.15 em diante: `%LOCALAPPDATA%\XnomercyApp-dados`. Reinstalar não mexe nela, e desinstalar apaga só o login.
- Até a 1.1.14: `%LOCALAPPDATA%\XnomercyApp`, a mesma pasta do programa.

**Saiu uma versão com defeito?** O app não volta para trás. Publique outra, com número maior e o código que funcionava. Toda versão precisa de uma nota em `Novidades.cs`, senão o `publicar-release.ps1` para.

## Advertências e auto-purge

**Advertências**

- **Chamada do CTA:** na hora do evento o bot chama quem criou, no tópico, com o botão "Fazer chamada" (`/chamada` faz o mesmo). A lista vai para o canal de logs e **nada é gravado** até um Líder ou Vice conferir as faltas e confirmar.
- `/advertencia` grava a falta e manda DM só para os nicks informados. `/advertencias` mostra a contagem.
- Cada uma vale 30 dias, contados do dia em que foi dada. Com 3 dentro desse prazo, a resposta mostra ⛔. O bot **não expulsa ninguém**: isso é com a liderança.
- **Leia a resposta do comando.** A falta é gravada sempre, mas a DM pode não sair:
  - 🔎 o registro não diz de quem é o nick. Escolha a pessoa na lista que o bot mostra, e a DM sai na hora.
  - ❓ não está no Discord, ou 📪 está com a DM fechada. Avise à mão.
- Deu errado? `/advertencia_remover` tira a última daquele nick.

**Auto-purge**

A cada 6 horas o bot compara quem tem `[NM]` no apelido com a lista da guild no Albion. Quem saiu da guild perde o cargo Membro, ganha Amigo e vira `[AMG]`. Para isso a pessoa precisa faltar em 2 conferências seguidas, e a lista do Albion precisa ter vindo completa.

- **Rebaixou alguém que está na guild:** devolva o cargo Membro, tire o Amigo e ponha `[NM] Nome`, com o nome igual ao do jogo.
- **Aviso de apelido que não dá para conferir:** acerte o apelido no Discord. Ele volta a ser conferido sozinho.
- **"Auto-purge parado" no canal financeiro:** a API do Albion não respondeu, ou mandou a lista incompleta, 3 vezes seguidas. Quem sair da guild continua com o cargo até ela voltar. Se passar de um dia, confira a lista à mão.

## O teste do GitHub ficou vermelho

A cada push para o `main`, o GitHub roda as duas baterias de teste (CI). Os dois serviços estão com o "Wait for CI" ligado no Railway: o deploy espera o resultado e **não sai** se algo falhar. O que está no ar continua no ar.

1. Veja o que falhou, dentro da pasta do projeto:

   ```bash
   gh run list --limit 5
   ```

   ```bash
   gh run view --log-failed
   ```

2. Procure a linha com `FALHA`. Corrija, rode a bateria no PC e faça outro push.
3. **Falhou no GitHub e passa no PC?** O GitHub usa Linux e baixa o bot do `main` para testar o site. Confira se a mudança do bot que o site espera já foi publicada.
4. **GitHub fora ou sem minutos e é urgente?** Rode as duas baterias no PC, desligue o "Wait for CI" no Railway só para esse deploy e ligue de novo depois. O site é repositório privado: são 2.000 minutos grátis por mês, uns 3 por push.

## Teste com Postgres descartável

Sobe um banco temporário no seu PC, separado da produção, e apaga no final. Só precisa preparar uma vez, em cada pasta (bot e site):

```bash
python -m venv .venv-testes
```

```bash
.venv-testes/Scripts/python -m pip install -r requirements-testes.txt
```

Para rodar:

```bash
.venv-testes/Scripts/python testes_banco.py
```

A última linha deve dizer "N de N passaram". Testado com Python 3.12.

Na pasta do bot, o `test_percurso_real.py` usa o bot inteiro como uma pessoa usaria, num Discord de mentira: todos os comandos, todos os botões (com clique duplo), as tarefas automáticas e a conta da prata no fim. Comando, botão e tarefa novos entram nele sozinhos. Para ver passo a passo o que o bot respondeu:

```bash
PERCURSO=percurso.txt .venv-testes/Scripts/python testes_banco.py test_percurso_real.py
```

## Restaurar o backup

O bot posta `xnomercy-backup-AAAA-MM-DD-HHMM.json.gz` no canal #financeiro, ou no que você escolher em `/configurar_canal` (Cópia do banco). **Guarde cópias fora do Discord também.**

Se algum cargo de fora da staff enxergar o canal, a cópia **não sai**: o bot avisa no #financeiro qual cargo é. Para conferir na hora, use `/backup_agora`.

1. Crie um Postgres **novo** no Railway. Não restaure por cima do banco atual; o script recusa se já houver dados.
2. Aponte o `DATABASE_URL` do bot **e** do site para o banco novo. Suba os dois uma vez: cada um cria as suas tabelas.
3. **Pare os dois.**
4. No seu PC, dentro da pasta do bot, com o `DATABASE_URL` do banco novo no ambiente, compare primeiro:

   ```bash
   python restaurar_backup.py ARQUIVO.json.gz --conferir
   ```

5. Restaure. Se algo não bater, nada fica gravado:

   ```bash
   python restaurar_backup.py ARQUIVO.json.gz --restaurar
   ```

6. Confira se o "saldo total conferido" faz sentido e suba o site e o bot.
7. Crie de novo as senhas em `/gestao/usuarios`: logins de usuário e senha voltam bloqueados.

Preços e catálogo não estão na cópia, o sistema baixa de novo. As imagens das composições também não: suba de novo no site as que ainda usar. Mensagem em massa na fila é apagada e evento que esperava ação do bot vira "finalizado": o script lista esses eventos, recrie os que ainda valerem.

Depois de restaurar, **não apague o banco antigo** até conferir tudo.

## Para mexer nas telas do site

O site não roda código escrito dentro do HTML. Isso impede que um nome digitado por alguém vire código na tela dos outros.

- Botão novo: `data-onclick="funcao('texto', this)"`, e nunca `onclick=`.
- `<script>` novo dentro de uma página: `<script nonce="{{ csp_nonce }}">`.
- Nunca guarde o HTML das páginas em cache (Cloudflare): cada visita leva um código próprio. Imagem, CSS e JS podem.

O `test_csp.py` acusa quem esquecer.

## Regras do negócio que já foram decididas

- **Taxa:** o reparo sai primeiro e as taxas incidem sobre o resto, no bot e no site. Loot 10 mi, reparo 2 mi, taxas 10% e 5% = 6,8 mi.
- **Mudar a taxa:** `/configurar_taxa` ou `/gestao/taxas`. Gravam no mesmo lugar e valem para os dois. Aceitam de 0 a 100.
- **Mensagem em massa:** escolhe o cargo na hora, com a opção de mandar para todos.

## Em aberto

A lista fica no cofre, na nota **Pendências XnoMercy**, inclusive o que só você pode fazer. O que a revisão de dezembro mudou está em `CORRECOES-2026-12.md`.

Para o que depende de captura com o jogo aberto, veja `PENDENCIAS.md`. Mais sobre testes em `COMO-RODAR-TESTES.md`.
