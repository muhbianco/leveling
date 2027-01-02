# Leveling Keeper

Mantém a sessão do [Leveling Idle](https://levelingidle2d.com.br/jogar) aberta na hel1 enquanto o
navegador do jogador não pode ficar aberto. O painel fica em `https://leveling.muhbianco.com.br`, só
para os e-mails Google de `ADMIN_EMAILS` (dono) e `PLAYER_EMAILS` (jogadores liberados).

- **Uma instância por jogador, no máximo 2 (`MAX_SLOTS`, desde 02/01/2027; já foram 4).** O jogador entra com o Google, informa
  caçador e senha do jogo e ganha a própria instância (Chromium, tela e tela remota próprios).
  Cada conta Google só vê e controla a própria.
- **Slots e IPs.** O jogo derruba todas as contas acima de 2 pelo mesmo IP: 2 vagas por IP, e o
  config recusa mais que isso. Cada vaga manda só o tráfego do jogo (o relay
  `levelingidle2d.com.br:443` pela Cloudflare e o endereço direto antigo
  `game.levelingidle2d.com.br:8443`, que saiu do DNS por volta de meados de dezembro) por um
  proxy SOCKS5 nosso (`app/egress.py`) preso a um IP: as vagas 1 e 2 pelo `egress-main` (IP
  principal); o `egress` (floating IP da Hetzner) leva a 3 e a 4, e está sem vaga desde 02/01/2027. Nenhuma sai direto: a saída
  padrão dos containers é o 1º endereço da `eth0` (em 19/12, o floating IP), e até essa data as
  4 vagas apareciam para o jogo com o mesmo IP. Isso vale para **pessoas diferentes, sem troca de
  itens ou gold entre as contas**: foi o que o dev do jogo (Jumpy, Discord, 06/11/2026) disse que
  não é multi-conta; o limite deles é de 2 contas por pessoa e eles verificam comportamento (passar
  ouro para uma conta só). Por isso só o dono pode ter uma 2ª conta (a conta extra, abaixo), e o
  keeper nunca passa nada de uma conta para outra. O IP sai do **número da vaga**, nunca de quem é o dono:
  a conta extra entra na regra de 2 por IP como qualquer vaga.
- **Várias contas do jogo por instância.** O jogador cadastra até 20 contas (caçador + senha) e
  escolhe qual a instância usa. Trocar de conta fecha o Chromium e apaga o perfil da instância
  (o token da conta anterior mora nele), então a próxima abertura entra com a conta nova. A chave
  liga/desliga não muda na troca. Salvar um caçador que já está na lista só troca a senha dele.
- **2ª conta do dono no mesmo login (`OWNER_SLOTS=2`): desligada desde 01/01/2027**, quando o dono
  desativou a 2ª conta dele (funcionou de 21/12 a 31/12). Para voltar: `OWNER_SLOTS: "2"`,
  `MAX_SLOTS: "3"` e mais 1 núcleo e 1 GB no `infra/docker-stack.yml`. Como funciona: o dono não
  precisa entrar com dois e-mails para cuidar de duas contas: o painel mostra abas "Conta 1 · Conta 2" e
  "+ Adicionar 2ª conta" (caçador e senha da outra conta do jogo). A 2ª conta ocupa uma vaga como
  qualquer outra (foi a 4, pelo floating IP com a 3) e tem chave, rotinas (masmorras, minas,
  cartas), tela remota, eventos e "assumido" próprios. **Não tem** mercado, Chaves e pedras,
  cérebro nem a conta do arquivo de segredos (essas ficam só na principal, a vaga 1). A aba
  escolhida fica na URL (`?vaga=4`) e vai em toda chamada no cabeçalho `X-Keeper-Slot`; o servidor
  só aceita uma vaga do próprio e-mail (de outra pessoa: `sem_instancia`, nunca a principal no
  lugar). A vez das masmorras continua uma instância por vez, contando as duas do dono. Apagar: a
  2ª conta sai pelo botão da aba dela; a principal só sai depois dela. No `slots.json` a vaga extra
  guarda o e-mail com o prefixo `extra:`, para uma versão antiga (rollback) deixá-la parada e
  ocupada em vez de ligar mercado e a conta do servidor nela. Com `OWNER_SLOTS=1` a vaga extra
  fica guardada e parada.
- **Uma conta ativa em uma instância só.** Se a conta já é a ativa da outra vaga (nome comparado
  sem diferenciar maiúsculas), ativar é recusado, e criar a instância com ela também: duas vagas na
  mesma conta gastariam as duas vagas de IP e uma derrubaria a outra.
- **Ligado:** o servidor abre o jogo num Chromium de verdade e fica conectado.
- **Desligado:** o navegador do servidor fecha.
- **Sai sozinho** quando a conta entra em outro aparelho: basta abrir o jogo no PC. O keeper
  nunca volta sozinho; ligue quando sair (ver "Quando o dono assume o jogo").

## Acesso à tela remota de outro jogador (`app/access.py`)

Papéis (dono, 20/12/2026):

- **Dono** (o primeiro de `ADMIN_EMAILS`, vaga 1, e a 2ª conta dele): é admin e o único com mercado
  e cérebro, só na vaga 1. Pedidos e acessos são por vaga: os outros veem as duas contas do dono
  como duas instâncias e pedem cada uma em separado; o dono responde na aba de cada conta.
- **Admin** (`ADMIN_EMAILS`, vagas 2 e 3): vê o card "Instâncias dos outros jogadores", pede acesso
  e entra pelos dois modos abaixo.
- **Jogador** (`PLAYER_EMAILS`; nenhum desde 21/12): vê o mesmo card e pede acesso como o admin, mas **só
  entra pelo pedido que o dono aceitou**. "Abrir minha instância" nunca o cobre, nem "para todos":
  ele não vê esse acesso, não é avisado e não aparece em "Para quem".

Há dois modos, e os dois pedem **tempo** (1 h, 4 h, 12 h ou sempre aberto) e **motivo**.

**Pedir acesso** (quem quer ver):

1. **Pedido.** O admin ou o jogador clica em "Pedir acesso", escolhe o tempo e escreve o motivo. O keeper manda
   ao WhatsApp do dono da instância (`PLAYER_PHONES`) um convite
   `https://leveling.muhbianco.com.br/acesso/<token>`, que vale **4 h**.
   - O envio é pela WuzAPI, na sessão do MegaPromoOz (a mesma do sesi-vagas).
   - O pedido aparece também no card "Acesso à sua instância" do painel do dono. Isso vale com o
     WhatsApp fora do ar e com o dono sem telefone cadastrado.
2. **Aceite.** O dono abre o convite. Sem sessão, ele passa pelo Google e volta para o link.
   - Ele aceita (vale o tempo pedido, **contado a partir do aceite**) ou recusa.
   - Quem aceita é a **sessão Google do dono**; o token só localiza o pedido. Um link encaminhado
     para outra conta mostra "outra conta" e não libera nada.
   - No disco fica só o hash do token.
3. **Uso.** Quem pediu recebe um WhatsApp com `/remota?slot=N` e abre com a sessão Google dele.

**Abrir minha instância** (o dono, por conta própria):

- No card "Acesso à sua instância", o dono escolhe para quem (um admin ou **todos**), o tempo e o
  motivo. Quem recebe é avisado no WhatsApp.
- "Todos os jogadores" vale para qualquer admin, inclusive quem entrar depois. Para o jogador, não:
  o pedido pendente dele continua com o dono.
- Abrir de novo para o mesmo destino troca o tempo e o motivo.

**Fim.** O acesso cai quando:

- o prazo vence ("sempre aberto" não vence);
- o dono fecha (no painel), ou quem recebeu abre mão do acesso pessoal;
- o dono apaga a instância;
- alguém sai da lista de e-mails.

A tela remota aberta reavalia a cada mudança no slot. Se ninguém mais cobre quem está vendo, ela
cai na hora (WebSocket fechado com 1008) e a página para de reconectar. Perder o acesso pessoal
com a instância ainda aberta para todos não derruba a tela.

Regras:

- **Um pedido por par de cada vez.** Um pedido recusado segura o próximo até o convite expirar,
  para o WhatsApp do dono não virar alvo de insistência. Quando o WhatsApp falha, dá para pedir de
  novo.
- **Eventos do dono:** pedido (com tempo e motivo), aceite, recusa, abertura, fechamento e cada
  abrir/fechar da tela por outro jogador.
- **Só a tela remota.** Ligar ou desligar, contas e apagar a instância continuam só com o dono.
  Enquanto alguém está na tela remota, o robô daquela instância só observa.
- **A conta do jogo do arquivo de segredos é só do dono** (o primeiro de `ADMIN_EMAILS`), na vaga
  principal dele, mesmo com todos os jogadores admin. A 2ª conta do dono usa as contas dela.
- **Sem troca de itens ou gold entre as contas.** É a condição combinada com o dev do jogo
  (ver "Slots e IPs"). Usar o acesso para isso transforma pessoas diferentes em multi-conta.

## Quando o dono assume o jogo (`app/takeover.py`)

**Uma conta, um aparelho.** O jogo não deixa a mesma conta em dois lugares: um derruba o outro e,
repetindo, o jogo bloqueia a conta por minutos. Por isso, depois de já ter jogado neste ciclo, o
keeper **nunca entra com a senha sozinho**.

- **Qualquer queda da sessão conta como o dono assumindo:** "acessada em outro dispositivo",
  "Sessão expirada", tela de login, ou **90 s sem dados do servidor**. O keeper desliga
  ("assumido") e fecha o navegador na hora, sem recarregar.
- **Desde 11/11/2026 o jogo nem sempre avisa a sessão antiga.** O outro aparelho vê "Você já está
  conectado" (`errors.auth.already_authenticated`) até o servidor liberar, e então o servidor só
  para de mandar dados ao keeper. Queda de rede volta sozinha em menos de 60 s (13 casos medidos
  em 12/11); 90 s de silêncio depois de jogar foram, em todos os casos identificados, alguém
  entrando em outro aparelho. Antes o keeper recarregava nessa hora, retomava pelo token e
  tomava a sessão de volta.
- **Para jogar sem briga:** desligar o keeper no painel antes de abrir o jogo.
- **Por 5 min o dono pode mandar o keeper voltar:**
  - painel aberto (consultou o status há menos de 15 s): modal "Você assumiu o controle do
    jogo", com "Keeper assume" e "Estou jogando";
  - painel fechado: WhatsApp com o link `/retomar/<token>`, que pede a sessão Google do dono.
- **Sem resposta, nada acontece.** O keeper continua desligado e o dono segue jogando. Para ele
  voltar depois, é ligar pela chave.
- **O primeiro login depois de ligar é livre:** ligar (pela chave ou pelo "Keeper assume") é o dono
  entregando o jogo. Voltar de um restart (deploy) com a chave ligada não conta: o keeper retoma
  pelo token; se o token morreu no intervalo, ele sai e avisa, como numa queda.

**Regressão de 11 e 12/11/2026.** Antes havia uma janela de 15 s que, sem resposta, entrava com a
senha. Nas duas vezes ela derrubou o dono, e o jogo deixou a conta desconectada por minutos:

- às 22:34, com "Sessão expirada";
- às 06:14, com recarga sem sinal que caiu na tela de login.

**Ainda não medido:** se um reinício do servidor do jogo mata o token do keeper. Se matar, o
keeper também sai e espera o dono.

## Como o jogo funciona (lido do cliente em 02/11/2026)

- **Conexão:** Phaser 3 + WebSocket binário em `wss://game.levelingidle2d.com.br:8443/ws`. A caçada
  e as automações (Auto-helper, auto-continuar…) rodam no servidor do jogo; o cliente só precisa
  continuar conectado.
- **Uma sessão por conta:** entrar em outro aparelho derruba a anterior ("Sua conta foi acessada em
  outro dispositivo"). A sessão derrubada não reconecta sozinha.
- **Às vezes a sessão derrubada vê "Sessão expirada"** (`errors.session.expired`) em vez de "acessada
  em outro dispositivo". Foi o que aconteceu nas 3 vezes registradas até 04/11/2026: duas do dono e
  uma do pugtimothy, sempre com o jogador voltando ao jogo. Entrar com a senha nessa hora derruba o
  jogador.
- **Login:** usuário e senha pelo WebSocket, sem captcha (o Turnstile é só do cadastro).
- **Token (relido do cliente em 12/11/2026):** `leveling.session-token`, gravado no
  sessionStorage e no localStorage quando o login dá certo (`onAuthOk`).
  - **O jogo apaga o token** (`clearToken`) a cada fim de sessão: outro aparelho, expirada, kick,
    inatividade. Só reinício e manutenção do servidor não apagam. Por isso, ligar o keeper depois
    de jogar em outro aparelho sempre pede a senha; não é falha.
  - Com o token salvo, abrir ou recarregar a página retoma a sessão sem senha e sem passar pela
    tela inicial (medido: 5 a 7 s).
- **"Erro desconhecido" depois do login (medido em 12/11/2026, com a conta ativa em outro
  lugar):** o jogo aceita a senha, grava o token e começa a carregar, mas a tela de acesso volta
  com "Erro desconhecido". Recarregar a página entra pela sessão em ~5 s. O outro aparelho fica
  com a tela preta em vez da mensagem "acessada em outro dispositivo" (lado do jogo).

## O que o robô faz e o que não faz

- **Só fica conectado.** Nenhum script injetado na página, nenhum clique dentro do jogo e nenhum
  disfarce: headers, user agent e marcadores de automação ficam como o Chromium manda.
  Exceção: as rotinas de mercado, masmorras, mina, cartas e Trono da Tormenta (mercado só na conta
  do dono; masmorras em toda vaga desde 01/12, uma vaga por vez; mina em toda vaga desde 08/12, o
  portal azul desde 13/12; o Trono desde 01/01; ver "Rotinas do dono") e, com a chave "Desenho
  econômico" da vaga ligada, o script que faz o jogo desenhar menos (ver "Desenho econômico").
- **Única interação:** preencher o login quando o jogo não tem sessão salva, no máximo 1 tentativa
  a cada 2 min (o jogo pode levar mais de 1 min carregando depois do login). Depois de 3
  tentativas sem entrar, trava até a senha mudar ou o jogador clicar "Tentar login de novo".
- **Login aceito mas parado na tela de acesso:** se, 15 s depois de enviar, a tela de acesso
  continua e o jogo já tem sessão salva (o "Erro desconhecido" acima), o keeper recarrega a página
  e entra pela sessão. Antes ele digitava a senha de novo 2 min depois: era a "segunda tentativa
  que funciona". A sonda só pergunta se a sessão existe; o valor nunca sai da página.
- **O login confere antes de enviar.** O keeper só clica em "Entrar" com os dois campos iguais ao
  usuário e à senha; o que estiver diferente ele redigita (até 3 rodadas) e, se não firmar, não
  envia nada e avisa nos eventos.
- **O gerenciador de senhas do Chromium fica de fora.** A cada abertura o keeper apaga o cofre do
  perfil (`Default/Login Data*`) e desliga a oferta de "Salvar senha?" (`credentials_enable_service`
  no `Preferences`). O Playwright 1.64 não liga `--enable-automation`, então sem isso o gerenciador
  funciona como num Chromium comum. Em 10/11/2026 os slots 1 e 2 tinham a senha do jogo salva: o
  Chromium preenchia o formulário junto com o keeper e, quando caía entre o selecionar e o inserir
  do `fill`, o campo ficava com o texto duas vezes (medido na imagem do keeper, com senha salva e
  CPU apertada: 16 logins errados em 250; com a conferência, 0 em 250). Senha salva ali também
  fica no volume praticamente em claro (`--password-store=basic`), fora da cifragem das contas.
- **Depois de jogar, não entra com a senha sozinho.** A sessão caiu: desliga e oferece ao dono,
  por 5 min, o "Keeper assume" (ver "Quando o dono assume o jogo").
- **Não simula presença nem responde anti-AFK.** Se o jogo encerrar por inatividade
  (`session.idle`), ser desconectado pelo servidor, suspender a conta ou acusar multi-conta por IP,
  o robô **desliga** em vez de insistir.
- **Recargas gentis:** backoff de 30 s até 15 min, com jitter. Mais de 8 aberturas/recargas numa
  hora sem chegar a jogar → desliga com erro.
- **Tela remota aberta = modo manual:** o robô só observa (não loga nem recarrega). O sair
  sozinho continua valendo: perder a sessão depois de jogar desliga o keeper e abre o "keeper
  assume" mesmo com alguém olhando a tela (12/11/2026: o modo manual segurou o aviso).
- **Se a caçada não continuar sozinha** depois que o servidor assume, retome pela tela remota.

## Rotinas do dono: mercado e masmorras (`app/market`, `app/routines`)

Plano, regras do dono e laboratório em `docs/mercado/plano.md`.

- **Exceção à regra "só fica conectado":** vale só para os slots de `MARKET_EMAILS`, com a conta
  ativa em `MARKET_GAME_USERS`.
- **O que muda nesses slots:** o robô navega no Mercado e nas Caçadas por cliques sintéticos no
  DOM (`element.click()`, `isTrusted=false`; nada fica injetado).
- **O que continua igual:** sem disfarce, sem simular presença e sem responder anti-AFK. AFK,
  modal desconhecido ou janela aberta = não mexe.
- **Chaves no painel** (card "Rotinas", `POST /api/routines`), gravadas em
  `/data/slots/<n>/routines.json` e desligadas até o dono ligar:
  - **Mercado:** câmbio 💎↔ouro com lotes, trava e livro.
  - **Chaves e pedras** (`materials`, sub-rotina do mercado, só na vaga do dono; 20/12): chaves das
    4 masmorras de Pedra até 400 no total e a Pedra à venda, com a guarda (30% de cada entrada)
    na bolsa; chave na vitrine até 100.000 e pedido a 90.000 (ver "Chaves e pedras" abaixo). Roda com a chave Mercado ligada.
    Pedra em mais de uma pilha na mochila (30/12): cada anúncio sai de uma pilha, a maior que o
    jogo aceitar (a vinculada à conta ele recusa), com a guarda conferida de novo na tela.
  - **Masmorras:** "gaste todas as chaves agora": gasta as da bolsa, as de Pedra primeiro, volta o
    herói para a caçada do grupo e desliga a própria chave (30/11).
    O jogo recusou a entrada 3 vezes seguidas (30/12: "Você já tem uma tentativa de chefe em
    andamento", 6 h repetindo): recarrega o jogo uma vez; se ainda recusar, volta para a caçada com
    as chaves na bolsa e desliga a chave. A recarga só sai com o servidor do jogo respondendo e
    ninguém na tela remota (no silêncio, o dono pode estar entrando em outro aparelho, e ela tomaria
    a sessão dele); sem poder recarregar por 10 min, volta para a caçada do mesmo jeito.
  - **Mina vermelha** (`mine`, com a hora em `mine_hour`, 0 a 23, padrão 4; 08/12) e **Mina azul**
    (`mine_blue`; 13/12): uma viagem por dia à mina, de madrugada, com todos os bilhetes vermelhos
    e depois todos os azuis; a **Prioridade dos minérios** (`mine_prio`: os ligados em ordem, de
    rubra, lunar, âmbar e cristal; padrão nessa ordem, pelo menos um) diz o que minerar; **Mina
    com dourado** (`mine_gold`, com `mine_gold_count` de 1 a 10 por dia e `mine_gold_portal` azul
    ou vermelho; 17/12) usa bilhetes dourados depois dos do dia; **Vermelha no Hostil**
    (`mine_hostile`; 18/12) põe o modo Hostil no portal vermelho, desligada é o Pacífico;
    **Lutar com a Fornalha** (`mine_boss`; 19/12) luta com a Fornalha Viva na Praça quando ela
    acorda (ver "Mina" abaixo).
  - **Subir cartas** (`cards`, com a sombra em `cards_target`, vazio = a de ATK mais perto de
    subir; em todas as vagas; 20/12, dono: "uma toogle que faz o keeper a upar a carta de ataque
    mais 'proxima'" e "precisa ter uma caixa pra selecionar qual das sombras/cartas upar. mostrar
    quantas tentativas ja tem cada selecao"). É um processo, não uma rotina contínua (dono, 20/12:
    "terá flag de iniciar o processo. a flag vai desligar sozinha quando o bot acabar. isso precisa
    pausar o mercado (pro owner) e não funciona se o heroi estiver fazendo masmorra ou mina"):
    ligar começa na hora; acabou o que fundir, a chave desliga sozinha com o motivo no painel e
    num evento. Não começa (409 `cartas_ocupado`, com o motivo) com o herói na mina, na hora da
    mina ou numa masmorra; para se o herói entrar numa delas, se o jogo perguntar se está aí (AFK;
    o robô não responde) ou depois de 3 esperas ou erros seguidos (janela que não fecha). Luta do
    Coliseu espera 1 min. Masmorra terminando a viagem: espera. Enquanto roda, o mercado pausa e a
    mina e as masmorras esperam. Abre o livro das cartas
    (dock CAÇADOR → Cartas; o painel virou um livro em 28/12, com "Equipadas" no lugar de "Sombras"). Sombra vazia com carta de ATK livre da espécie: equipa a
    melhor. Com 2 cartas livres da raridade da carta-alvo, de área até 50 níveis abaixo da espécie
    dela (a regra do jogo), tira a carta da sombra, funde (principal e os dois materiais escolhidos
    pelo keeper, conferidos no altar; sem animação, pela opção do próprio jogo) e põe de volta a que saiu; sem eles,
    sobe as cartas livres de raridade menor, três a três, com a principal de área que ainda sirva
    de material e os materiais de área mais baixa primeiro. Sem escolha, o alvo é a carta de ATK de
    raridade mais baixa (no empate, a sombra de mais ATK). Cartas livres de espécie com sombra
    nunca viram material. Carta que o altar não oferece (a do cadeado: a lista das livres não o
    mostra) fica de fora da sessão, com um evento no painel. `cards.json` da vaga guarda o nível de área de cada espécie (lido na
    busca do Álbum), as tentativas do keeper por sombra e raridade, a garantia de cada passagem
    como o jogo mostrou (a 10ª tentativa seguida sai com 100%), as sombras da última olhada (a
    caixa do painel) e a carta fora da sombra, que volta antes do fim do processo (ou, com a chave
    desligada, numa volta só de pôr a carta, depois de um reinício no meio). Até 30 fusões por
    olhada, e continua 1 min depois; não roda com alguém na tela remota.
  - **Lucro em Ouro ↔ Diamante** (`gold_profit`; chave desde 30/11, seletor com a seta para a
    moeda que lucra desde 02/12). Ouro: a sobra de cada volta fica em ouro; o ouro de giro não abre
    compra nova de cristal e a compra nova aberta sai; venda, recompra, pivô e chaves seguem
    iguais. Diamante (02/12; ordem própria desde 13/12): a recompra traz o mesmo cristal que
    vendeu, a sobra fica de crédito nos lotes e o crédito junto compra cristal numa ordem própria
    de 10 (ou 5) no topo ("compra do lucro em cristal", até 2 abertas), sem tocar no ouro das
    recompras que esperam. Antes, a recompra saía maior (11, 12, 61💎), fora dos tamanhos que
    enchem.
  - **Lucro real e pausas no painel (25/12):** "Lucro real do câmbio" soma só as ordens do robô que
    encheram, nas duas moedas (24 h, 7 dias, tudo) e no 💎 da última olhada; "a caminho" mostra o
    vendido que espera a recompra, o anunciado, as compras novas abertas e o lucro das voltas que
    ainda não virou 💎 (as chaves usam o ouro primeiro). O número antigo somava o
    ouro das voltas já na venda e não via o diamante. "Pausas de mais de 20 min" (`pauses.py`,
    tabela `pauses` do `market.db`, 90 dias) diz quanto de cada intervalo entre duas olhadas foi a
    espera do timer (2, 4, 8, até 15 min, de propósito) e quanto foi outra coisa: mina, masmorras,
    cartas, chave desligada, keeper fora do jogo ou do ar, janela na frente, falha. Só mede.
- **Keeper desligado, rotinas desligadas** (dono, 02/12: "quando eu desligar o jogo, tudo precisa
  desligar junto"): desligar o keeper (pelo painel, por erro ou porque a conta entrou em outro
  aparelho) desliga mercado, chaves e pedras, masmorras, mina (vermelha, azul e dourada), cartas,
  cérebro e aplicar sozinho, com um evento; a moeda do lucro, a hora da mina e os minérios ficam.
  Ligar rotina com o keeper desligado dá 409 `keeper_desligado` (no painel as chaves ficam
  travadas). No boot, um `routines.json` com rotina ligada e o keeper desligado também desliga.
  **Religar o keeper religa as que estavam ligadas** (dono, 20/12: "quando a gente religar a flag
  central. é faça as flags religarem como estavam antes de desligar"): a lista fica em `resume` no
  `routines.json` e é usada uma vez. A masmorra com a vez em outra instância fica desligada, com
  um evento; uma que não exista mais na vaga é pulada.
- **As duas não disputam a tela:** um lock único da página. Enquanto a rotina de masmorras gasta
  chave de chefe (sai e entra a cada luta), o mercado fica pausado e volta quando acabam as
  chaves. Na masmorra em grupo, inclusive nas Dimensionais, o auto-masmorra encadeia sozinho e a
  rotina só olha o HUD: o mercado segue olhando (03/12), e cada olhada do HUD espera a vez no
  lock, para não ver nem fechar um modal que o mercado abriu.
- **A tela remota não pausa as rotinas:** o dono assiste por ela. Sair da masmorra pela tela
  remota, com chave sobrando, desliga a chave das masmorras.
- **Masmorras nas outras vagas (01/12):** toda vaga tem a chave "Masmorras" no próprio painel,
  ligada pelo jogador da vaga (sem a lista `MARKET_GAME_USERS`); mercado, lucro em ouro e cérebro
  seguem só na vaga do dono (o primeiro de `ADMIN_EMAILS`, que também precisa estar em
  `MARKET_EMAILS`; outro e-mail na lista é ignorado com aviso no log, 20/12). Só uma vaga faz masmorra por vez (dono: "a chave que
  ligar primeiro, bloqueia o outro slot", `app/routines/turn.py`): ligar com a vez de outra vaga dá
  409 `masmorra_em_uso` com a instância, e a rotina confere a vez antes de clicar. A vez volta quando
  a chave desliga (no painel ou sozinha, no fim das chaves).
- **CPU (`app/cpuprio.py`), três níveis para o desenho do jogo (processo GPU):** a vaga do dono
  com mercado ligado (ou fazendo masmorra) em nice 10; outra vaga com a masmorra e a vez em 15
  (o mercado e o cérebro do dono seguem ligados enquanto outro jogador faz masmorra: fica acima da
  sessão, abaixo do mercado); as só de sessão em 19. A vaga muda de nível quando liga ou desliga a
  masmorra: `ulimits: nice: 20` no serviço deixa o nice descer sem privilégio (até 0, nunca
  abaixo). O feed recebe os quadros do jogo em toda vaga desde 21/12 (dono: "o painel mostra o
  que está acontecendo in-game. coloque-o em todas as vagas"): cartão de Moedas em toda vaga, só
  para o dono da vaga, e a Pedra contada na corrida. Só leitura: sem mercado nem cérebro fora da
  vaga do mercado. Custo medido antes: o Python do keeper inteiro em ~1,3% de um núcleo com a vaga
  1 decodificando (o Chromium é que pesa).
- **Desenho econômico (`app/draw.py`; 02/01):** chave por vaga no painel, desligada até o dono da
  vaga ligar. Dono, 01/01: "não é só trono. tem um monte de outras rotinas que rodam. principalmente
  na vaga 1. já existe um roteamento de cpu. não quero apertar demais".
  - **Por quê.** Medido na hel1 em 01/01 com as 3 vagas: container a 452% de 450%, 100% dos períodos
    estrangulados; o desenho do jogo em software levava ~3,8 núcleos para mostrar 1,1, 0,3 e 0,1
    imagens por segundo, e o JS das rotinas ficava atrás dele na mesma página.
  - **O que faz.** Com ninguém na tela remota, a página calcula ~30 quadros por segundo (o passo sem
    desenho do próprio motor, `game.headlessStep`, o mesmo da luta do Trono) e desenha poucos: na
    vaga com rotina rodando (os níveis da prioridade de CPU), até 4 imagens por segundo e no máximo
    1/3 do tempo; na só de sessão, até 1 por segundo e 1/5 do tempo; nunca mais de 10 s sem imagem.
    A prioridade de CPU e o teto do container não mudam.
  - **Volta ao normal** na hora em que alguém abre a tela remota ou desliga a chave; sozinha, se o
    keeper ficar 20 s sem falar com a página ou se o jogo recusar o passo sem desenho (o painel diz).
    O jogo recarregou: o gancho volta na batida seguinte (5 s). Na luta do Trono vale o ritmo dela.
  - **O que depende de imagem:** só a tela remota e a miniatura do painel, que pode mostrar a última
    desenhada (até 10 s atrás). Nenhuma rotina lê imagem.
  - **Medir:** o painel mostra quadros e imagens por segundo embaixo da chave, e o log traz a linha
    `light draw: … steps/s, … images/s` a cada 10 min por vaga. Laboratório de 02/01 com o motor do
    jogo, 3 vagas e o mesmo teto (`_refs/leveling-bancada/port/desenho/rodar.sh`, fora do
    repositório), sempre com 100% dos períodos estrangulados antes: com imagem pesada, CPU de
    350–450% para ~200%, de 1 para 17–19 quadros por segundo e a resposta da página às rotinas de
    ~1 s para ~2 ms; com imagem leve, de 280–450% para ~320%, de 2 para ~24 quadros e de ~200 para
    até 10 ms. Cada imagem usa vários núcleos de uma vez: quanto mais barata, mais imagens saem e
    menos a CPU cai. O ganho certo é a folga da página, não a CPU do container.
- **Mina (`app/routines/mine.py`, `mine_ui.py`; 08/12, portal azul e minérios em 13/12):** dono:
  "um toogle que vai fazer os portais vermelho de madrugada, onde tem menos players", "o foco vai
  ser o veio vermelho" e, em 13/12, "criar toogle pra fazer o portal azul tbm" e "sub toogles pra
  escolher qual minerio focar: cristal bruto, ambar, rubro, lunar".
  - **Quando:** uma vez por dia **por conta do jogo**, a partir da hora escolhida no painel
    (Brasília), numa janela de 2 h; o dia fica em `/data/slots/<n>/mine.json` (sobrevive a
    reinício, com a viagem em andamento e a caçada de onde o herói saiu).
    - Cada conta da vaga tem o seu dia (`accounts` no arquivo). Em 10/12 o Acais minerou às 03:00
      e a margot, ativa depois na mesma vaga, ficou sem a viagem dela às 07:00, porque o dia
      feito era da vaga.
    - Troca de conta no meio da viagem: a viagem da conta anterior fica como feita no dia dela.
    - Portal ligado depois da viagem do dia (13/12, dono: "libera a mina azul no mesmo dia"): a
      viagem grava os portais com bilhete jogado (`done` no `last_trip`), e um portal ligado
      depois ainda tem a viagem dele no mesmo dia, na hora marcada e dentro da janela, sem passar
      de novo pelos feitos. Em 13/12 a vaga 1 fez o vermelho às 02h, o dono ligou o azul para as
      11h e nada aconteceu: o dia já contava como feito. Com o dia feito, o painel diz "próxima
      viagem amanhã às HH:00".
    - Portal sem bilhete (ou sem conseguir entrar) fica em `tried`, com a hora da tentativa, e só
      segura aquela hora: na mesma hora não tenta de novo (o painel diz "sem bilhete no portal
      ... às HH:00"), mas mudar a hora no painel tenta de novo no mesmo dia. Em 14/12 a vaga 2 não
      achou bilhete à 01h, e a viagem das 14h e a das 16h ficaram em "próxima viagem amanhã": a
      regra de 13/12 contava o portal sem bilhete como feito.
    - O arquivo de antes de 10/12 não diz de qual conta era o dia, então não segura nenhuma.
  - **Entrada:** sai da caçada (guarda qual, como as masmorras), abre Mineração → Portal vermelho,
    a sala da própria faixa (nunca a de baixo, que entra como invasor) e um bilhete vermelho; no
    azul, Portal azul e um bilhete azul (sem sala). O Dourado só com a chave dele (abaixo); nunca
    compra bilhete vermelho ou azul.
  - **Todos os bilhetes** (dono: "utilize todos os tickets vermelhos, depois volte a caçada de
    grupo"): cada um até o fim (dono: "3 rubras eh pouco. vamos jogar até o fim"); acabou um,
    fecha o resumo e entra com o próximo: os vermelhos (chave Mina vermelha) e depois os azuis
    (chave Mina azul). Portal sem bilhete (ou que não entrou 3 vezes) fica para amanhã; sem mais
    nenhum, volta. O dia fica feito mesmo sem bilhete nenhum.
  - **Janelas que o jogo abre sozinho** (02/01/2027, vaga 3): o resumo da mina e o "De volta do
    Coliseu" podem abrir dezenas de segundos depois, no meio da entrada ou da volta. Nunca contam
    como recusa: fecham pelo botão delas em qualquer passo, e o resumo atrasado vai para os eventos
    com o número do bilhete. Uma pergunta que não se conhece segue recusada. A volta que não abriu a
    tela das Caçadas é tentada de novo por ~1 min, e nunca tira o herói da mina.
  - **Bilhete dourado** (dono, 17/12: "a toogle vai entrar em qualquer mineracao com ticket
    dourado ligado. caso a conta nao tenha ticket dourado, fica entendido que precisa comprar.
    custa 10 diamante. só não vai comprar se não tiver diamante disponivel" e "o keeper deve
    primeiro consumir as viagens free. e depois usar dourado. mas o usuario decide se vai usar e
    quantos vai usar"): com a chave Mina com dourado, depois dos bilhetes do dia a viagem entra
    com o dourado (1h, vale em qualquer portal) no portal escolhido, quantas vezes o painel
    disser. Sem dourado na conta, compra 1 no botão do painel do jogo ("Comprar dourado 💎10"), só
    com o saldo de diamante do HUD cobrindo o preço e o preço até 10 (mais caro: não compra). O
    Entrar com ele pede "USAR O BILHETE DOURADO?": a rotina confirma "USAR DOURADO" só quando foi
    ela que escolheu o dourado. Sem diamante, o dourado fica para amanhã e a viagem volta.
    Depois do "USAR DOURADO" a rotina espera o jogo fechar o painel (até 5 s): desde 19/12 o
    Entrar do jogo só pede a entrada 1,7 s depois do clique e só com o painel aberto (20/12, vaga
    2: fechado em 1,5 s, o dourado comprado não entrou). Comprado e sem aparecer no painel
    (`compra_falhou`), não compra outro na mesma viagem (19/12, vaga 3: 3 compras seguidas).
    Dono, 17/12: "enquanto houver tickets comuns, o keeper nao consome nem compra dourado" e
    "as toogles devem ser isoladas": com bilhete do dia sobrando num portal de chave ligada
    (um que não entrou), o dourado fica guardado e a viagem volta; o aviso do próprio jogo
    ("Você ainda tem N bilhete(s) do dia deste portal") também cancela, se a chave desse
    portal estiver ligada. O de chave desligada não conta: só Mina vermelha + 5 dourados no
    vermelho joga os vermelhos do dia e depois os dourados, com os azuis na conta. O limite do
    painel é do dia: o "Minerar agora" usa só o que falta dele (`gold_day` no `last_trip`).
  - **Bag cheia no vermelho** (dono, 17/12: "sempre que a bag no portal vermelho encher ... o
    keeper precisa desprezar as pedrinhas comuns, para caber mais pedra rara" e "somente no
    portal vermelho (ticket dourado ou comum)"): a bag conta casas (a placa "Bag 27/28"; muda por
    conta e por portal: a mesma conta tinha 42 no azul e 28 a 30 no vermelho), com até 300
    pedrinhas por casa e uma casa por rara. Na Praça, a cada 5 s: com 2 casas livres ou menos,
    abre a bag, clica numa pilha de Pedrinha da Mina ("Clique para jogar fora"), põe a quantidade
    das menores pilhas que deixam 4 casas livres (mais 30, as que chegam durante a pergunta) e
    confirma "Jogar fora" (visto ao vivo: 6/30 → 5/30). Raras, Cristal Bruto, Coração e as casas
    de ampliar a bag nunca. No azul a bag não joga nada fora ("nada se perde"). O primeiro
    descarte de cada bilhete vira evento; o total vai no fim do bilhete e da viagem.
  - **Poção de vida no vermelho** (dono, 18/12: "no portal vermelho, tu precisa usar pot de vida
    quando estivermos com vida baixa. baixou 70% da vida, pode potar" e "as vezes aparece boss pra
    lutar"): com a vida do herói (o `hp`/`maxHp` do próprio ator no cliente) a 70% ou menos
    (`POT_BELOW`), o laço da página clica a poção de vida da barra rápida (`.slHudQuickBtn` com
    aria-label "Poção ...", a "Poção Grande" do Z; a de mana e a de sombra nunca), uma a cada
    1,5 s, só na Praça e só com a rotina jogando. As poções vão nas contas do bilhete.
  - **Prioridade dos minérios** (dono, 13/12: "fazer as toogles seguir prioridade por ordem. ex.
    1 - cristal bruto 2 - ambar"): os ligados numerados no painel, com setas; ligar põe no fim. As
    raras acima do Cristal bruto o herói vai buscar onde estiverem; as abaixo dele, só a uma tela.
    Entre as prontas, vai na de menor custo: a caminhada (reta ou por um túnel do mapa) mais 20 s
    por posição na prioridade (dono, 18/12: "estava do lado de uma pedra lunar, ela ta com
    prioridade 2, e o boneco não pega ... ficamos passeando por minutos do lado de uma pedra
    lunar"). Assim a rubra a poucos passos vem antes do lunar do lado, e o lunar do lado antes da
    rubra do outro lado da Praça; andando para uma, só troca por outra 10 s melhor. Sem rara
    pronta, o Cristal bruto enche a espera, perto da que volta primeiro. Cristal bruto em 1º: o
    cristal mais perto. Cristal bruto desligado: espera parado até a pedra voltar. O `mine_ores`
    do patch 17 (só quais, sem ordem) vira a ordem padrão. O plano de 08/12 (ciclo da rubra com os
    veios que cabiam no intervalo) saiu: no vermelho de 18/12 havia várias rubras na sala e o
    lunar do lado nunca cabia.
  - **Sem o AUTO do jogo** (dono, 18/12: "o auto acaba abandonando o veio na metade ... a pedra
    rara só no dropa no fim do veio ... quero que voltemos pro bot que traca percurso e prioriza
    as pedras raras de fato"): a cada passo o AUTO é desligado (ligado na mão ou de antes) e a
    Prioridade do AUTO do jogo não é mais posta. Veio colorido começado vai até o fim: com a carga
    no meio o passo não troca de veio nem quando a rara do alvo fica pronta, e na troca de carga o
    jogo segue sozinho no mesmo veio (parado ali 6 s, o clique nele). A vaga do próprio herói no
    veio (`left`/`right` com a `entity` dele) não conta como ocupada: com ela, ao vivo em 18/12, o
    veio parecia cheio na troca de carga e o passo levava o herói para outro, deixando vários
    âmbares com 1 de 2 cargas. O planejamento do intervalo só conta veio inteiro (as cargas que
    faltam nele). O tempo da carga colorida é medido no cartão do jogo no começo dela ("0:44
    restantes 1 / 76": ~45 s com a Picareta Nobre; com os combos dos mini-jogos, ~25 s), não mais o
    fixo. A carga de cristal larga na hora (ao vivo: com 12 de 64 golpes o clique num âmbar tirou o
    herói em 0,2 s), então as esperas são de cristal, o mais perto da rara.
  - **Mini-jogos dos veios** (dono, 18/12: "uma bola aparece se fechando, se conseguir clicar ali
    a tempo, um bonus vai se acumulando" e "as vezes começa um mini-game mais rapido, começando de
    uma bola enumerada 1, 2, 3, 4. podendo ir até 7"): a bolinha (`world.mine.crack`, 920 ms) e a
    sequência numerada (`world.mine.rachar`, 700 ms por bola) do cliente; um laço na página (20 ms)
    toca a bolinha a 60% do tempo e cada bola da sequência a 45%, no centro, com o
    `strikeCrack(x, y)` do próprio jogo (o mesmo do clique), só com a rotina jogando (o laço fica na
    página; o dono minerando na mão joga os dele). Ao vivo, 18/12: as bolinhas todas
    perfeitas (combo de 8 dá o estouro) e as sequências de 4 quebraram a pedra com +3 pedras. As
    contas (bolinhas, perfeitas, combos cheios, sequências quebradas, pedras) vão no painel e nos
    eventos de cada bilhete. Defeito do cliente visto ao vivo: com um quadro atrasado, uma bola da
    sequência não chega a ser desenhada, a lista dos números na tela (`racharNums`) fica com buraco
    e o `endRachar` do jogo quebra nele antes de se limpar; daí toda sequência nova morre no
    `onRachar` (a página ficou sem o 2º mini-jogo até o laço tirar os buracos, fora de sequência).
  - **Dentro:** no vermelho, modo Pacífico (dono, 18/12: "nao quero mais entrar hostil, vamos
    sempre pacifico. ou coloque toogle pra isso tbm"); com a **Vermelha no Hostil** ligada, o
    Hostil. O azul não tem modo. Os veios vêm do próprio cliente do
    jogo (o `miningPush` que ele já recebe), só lidos; o clique num veio é o do próprio jogo
    (`world.mine.click`, o que o toque no canvas chama), e o servidor leva o herói até ele, na
    tela ou não (com o navegador a 100% a câmera mostra pouco do mapa). Veio dividido com um rival
    (cada um numa vaga) também serve: a pedra é por carga. Veio grande com
    alguém na vaga é cheio (a carga dele leva ~1:40); veio com rival em cima fica de fora, e veio a
    menos de 500 do chefe acordado também (dono: "ignore boss, vai pros veios"; a Fornalha Viva
    acorda na Hora Vermelha, 13:00 e 20:30, ao lado da rubra do centro, e derruba quem está ali).
  - **A Fornalha Viva** (dono, 19/12: "nosso objetivo é aprender a matar a fornalha viva. quando o
    banner dela aparecer, vamos segui-la e vc vai aprender a desviar, mata-la sem morrer" e "a tecla
    espaço é o dash"; aprendido ao vivo no dourado vermelho de 19/12, Fornalha Nv 500 derrubada em
    6 min sem o herói cair). Com a chave **Lutar com a Fornalha**, quando o banner dela aparece
    ("Clique para ir até o boss", o `setTarget` do próprio jogo) o passo para de clicar em veio e
    um laço da página (`BOSS_JS`, a cada 40 ms) luta: segue o banner (o herói ataca a ~320 dela, o
    alcance do arco), afasta com as setas quando ela chega a menos de 260 (até 340: fora da mão
    dela, que bate ~1,7 mi sem marca a menos de ~170, e na borda da pancada), e desvia das marcas
    no chão antes do golpe, lidas do estado da sala que o jogo desenha (`world.mine.stamps`: x, y,
    raio, a hora do impacto): o golpe rápido (raio 110, ~0,7 s de aviso, em cima do herói, ~1,85
    mi), a bola de fogo (raio 150, ~1,1 s, em cima do herói, fogo no chão por ~2 s, ~3,1 mi: o mais
    difícil, ~170 de caminhada em ~1 s) e a pancada (raio 300 em volta dela, 1,55 s, ~5,1 mi).
    Escolhe a direção (das 8 das setas) que sai da marca e fica na faixa; parede bloqueia a
    direção por 1,2 s; quando andando (~175/s) não sai a tempo, o Rolamento (Espaço, recarga 3 s)
    logo no começo (ao vivo rende só ~20 de distância). Depois de cada desvio, o banner de novo; a
    poção é a do laço do gancho (≤ 70%). Ela caiu: anda por cima dos sacos (os de rara primeiro) por
    até 35 s e volta aos veios; durante a luta a bag fica com 8 casas livres, porque com a bag
    cheia de pedrinha o saco (~1.690 pedrinhas e 2-3 rubras) não entra (ao vivo, outro caçador
    levou os 8). A rotina não acorda a Fornalha: ela volta 30 min depois de cair e acorda sozinha a
    cada 15 min. Eventos: acordou, caiu (minutos e as contas: desvios, rolamentos, afastadas,
    golpes levados), os sacos; o fim da viagem soma lutas, quedas dela, golpes e sacos. Ao vivo em
    19/12: 112 desvios, 43 rolamentos, 8 golpes levados (5 deles antes da faixa de distância), 6
    poções. Sem a chave, os veios perto dela acordada ficam de lado, como antes.
  - **Caiu:** na Praça, troca de sala assim que o jogo deixa ("Trocar de sala em 29s"; 08/12 o
    herói caiu 2 vezes seguidas para o mesmo caçador renascendo na mesma sala); com pedra rara na
    bag o jogo não troca, e ele renasce na hora (18/12: esperando a troca ele ficou 30 s caído, até
    o jogo levantá-lo sozinho). No azul, renasce. AFK: para sem clicar. O Pacífico não protege de
    jogador no Hostil: em 18/12 um Nv 571 derrubou o herói (Nv 523) em ~3 s, com golpes de ~40% da
    vida, e a poção não segurou; caíram as pedrinhas e as rubras fora das casas protegidas (as
    10 rubras e os 3 âmbares protegidos ficaram).
  - **Saída:** cada bilhete acaba (1 h no vermelho, 2 h no azul): o jogo tira o herói e mostra o "FIM DA MINERAÇÃO"
    (a bag vai para a mochila); sem mais bilhete, volta para a caçada do grupo (ou a guardada).
    Herói numa caçada entre dois bilhetes: com a chave ligada, sai dela e segue. O dia gravado é
    o da viagem: a das 23 h que passa da meia-noite não apaga a do dia seguinte.
  - **Entrada lenta:** espera o herói aparecer na mina por 60 s depois do Entrar (a Praça demora a
    carregar com a CPU apertada). A viagem já é nossa antes do clique: chegando depois, o próximo
    passo segue com ele, e o bilhete conta quando ele aparece. Três Entrar sem efeito fecham o dia
    e o herói volta para a caçada.
  - **Chave desligada no meio:** o herói fica na mina com o AUTO até o bilhete acabar; acabado,
    fecha o resumo e volta para a caçada sem entrar com outro bilhete (já numa caçada, não mexe).
  - **A mina tem a vez** (dono, 08/12: "as 4 da manha, vc pausa todas as rotinas e faca somente
    mineracao, ateh acabar. depois volte as rotinas que ja estavam"): da hora marcada até o fim dos
    bilhetes, a rotina de masmorras termina a viagem do jeito de quando a chave é desligada (espera
    a luta de chefe acabar; no auto-masmorra sai na hora) e volta para a caçada, mas a chave fica
    ligada (`MINE_TURN`); o mercado pausa enquanto a mina está com o herói. Acabados os bilhetes,
    as duas voltam sozinhas. A rotina de masmorras também não mexe com o herói na mina por conta do
    dono (o "Sair" da mina é o botão da caçada e perde o bilhete).
  - **Medido em 18/12** (dourado no azul, ~50 min com o passo sem AUTO e os mini-jogos): 49
    cargas, 9 rubras (a rubra deu 2 pedras em várias cargas), 4 lunares e 2 âmbares; 361 bolinhas
    (344 perfeitas, 47 combos cheios) e 44 sequências quebradas (+74 pedras).
  - **Medido em 08/12:** portal azul (2 h, com o dono, AUTO e cliques na mão) 5.485 pedrinhas, 5
    âmbar, 3 rubras e 1 lunar; 2º azul (~1 h, com este ciclo) 53 cargas coloridas, 10 âmbar, 3
    lunares e 1 rubra. No vermelho o veio grande dá ~250 pedrinhas e 70% de chance da pedra por
    carga (o azul, 50 e 20%); às 18h45 e às 20h30 a Praça estava disputada (quedas para caçadores
    Nv 463 e 549 e para a Fornalha Viva): de madrugada é o horário certo, e a Hora Vermelha
    (13:00 e 20:30) é o pior.
- **Trono da Tormenta (`app/routines/throne.py`, `throne_ui.py`; 01/01/2027):** dono: "pega tudo que
  vc aprendeu e vamos criar um patch pro keeper. é ele quem vai fazer esse boss. vamos usar todo
  esses truques aprendemos aqui". Em toda vaga, uma luta com prêmio por dia e por chefe conhecido.
  - **Quando:** com a chave "Trono da Tormenta" ligada e o prêmio do dia pendente. O prêmio renova à
    meia-noite (Brasília; 5 min de folga), e quem diz se já foi é a tela do Trono ("Vencido hoje"). A
    mina, as masmorras e as cartas têm a vez; com o herói no Trono, elas e o mercado esperam. "Lutar
    agora" (`POST /api/throne/now`) sai já.
  - **A viagem:** guarda a caçada, sai, deixa o Status e a árvore de talentos do Trono, cria o grupo,
    luta sozinho, veste tudo, volta os talentos da caçada, sai do grupo e volta para ela. Nunca gasta
    diamante nem Cartão da Tormenta. O grupo nasce **aberto** na lista do jogo e não há como fechar:
    um estranho que entre nos 10 s para a contagem, e o keeper sai dele e cria outro (até 3 vezes). No
    grupo que já tinha gente antes ele não mexe.
  - **Tentativas** (`PLANS`; perder não gasta nada no jogo): 1ª e 2ª com o truque, 3ª sem as peças até
    o fim. Perdidas as três, desiste: volta para a caçada e desliga a própria chave (dono: "se fizer
    algumas tentivas e nao conseguir, o keeper precisa desistir. volta pra hunt e toogle desliga
    auto"). Ligar de novo zera a conta. Viagem sem derrota (o jogo caiu, não entrou): de novo em
    10 min, até 4. Um chefe que não cai depois de outro já ter caído no dia fica para amanhã, e a
    chave segue ligada.
  - **Talentos e Status** (dono: "pra hunt uso talento tree 1. pra esse boss, vamos usar talento tree
    2. status é sempre o 2"): `throne_talent` (2), `hunt_talent` (1) e `status_slot` (2) no painel; 0 =
    não trocar, que é o padrão das outras vagas (`OWNER_BUILDS` só na do dono). Com a da caçada em 0,
    volta a que estava ativa. A troca é grátis e só vale na cidade inicial (Seul). Slot vazio ou bloqueado não é
    ativado; fora de Seul a luta sai com os de agora e o evento avisa. A mina e as masmorras não
    trocam: ficam com a árvore da caçada.
  - **A luta** é um script na página (`BRAIN_JS`, a cada 30 ms), porque pede respostas de décimos de
    segundo. Ele lê o motor do chefe no cliente do jogo (os golpes marcados, a mecânica e as peças
    dela, o mapa da arena) e joga pelas teclas, pelo toque no desenho e pelos botões, como o jogador.
    Nada vai ao servidor por fora do jogo. Sem o keeper olhando por 45 s (mais que o prazo de um
    pedido à página), solta as teclas. O toque que não chega ao desenho (um botão na frente) ou não
    tira o herói do lugar vai pela entrada de toque do próprio jogo. Com o chat deixado escolhido pela
    tela remota o jogo ignora as teclas: o script tira o foco antes.
  - **A hel1 não é o PC do dono:** de lá são ~220 ms até o jogo (7 no PC) e a tela roda a ~3 quadros
    por segundo (01/01, container no teto da CPU). O motor anda no máximo 0,1 s por quadro: a luta
    corria a um quarto da velocidade, e as mecânicas estouravam o tempo. Na luta o script desenha 2
    vezes por segundo e calcula todos os quadros (`headlessStep`, 0,6 ms cada), conta os golpes pelo
    relógio de parede e desconta o ping que o próprio jogo mostra. O registro da luta traz o ping e o
    tempo de quadro medidos.
  - **Mecânicas do Abyron** (as sete, todas certas no jogo em 01/01): Maré Alta, Pérola do Abismo,
    Válvulas do Salão, Último Fôlego, Tentáculos do Salão, Selo da Tormenta e Disparo de Interrupção.
    As dos outros três chefes (`throne_js/others.js`) vêm do cliente do jogo e só foram provadas no
    motor dele, fora da tela: a 1ª luta com cada um é a prova de verdade.
  - **Desvio:** entre 16 direções e 6 distâncias, o ponto fora de todos os golpes na hora em que cada
    um cai; sem tempo, o Rolamento. As medidas do golpe valem o dobro do número no motor, e o servidor
    cobra ~0,2 s antes da hora da marca. Dá a volta na arena, e a escada do portão, embaixo, não conta
    como chão (dono: "fica preso na escada"; "a arena é circular"). Dois golpes fogem da regra, e eram
    quase todas as quedas: o **Giro da Cauda** (380 em volta dele) pega de 0,2 a 0,4 s **depois** da
    marca, e o 1º círculo do **Redemoinho** não machuca, só mostra onde o mar vai puxar (quem mata é o
    do meio, 1,9 s depois). Cada posição também vale pelo espaço entre o chefe e a parede: encostado
    nela o Rolamento (recarga de 3 s) não anda nem protege.
  - **O truque** ("Entrar sem as peças", ligado; dono: "sempre com esse truque"): a vida do chefe sai do
    Poder do herói na entrada e trava no primeiro dano (5 bi vestido, 107 milhões sem nada no Desafio
    2). Sem as peças, um dano; só desvia enquanto o jogo encolhe a vida dele no começo das mecânicas
    (36 a 50 milhões, e depois ~17). Quando ela já cabe nos golpes (60 milhões), cozinha em SEMI (dono:
    "comece batendo"). Mecânica certa e vida que cabe: MANUAL até os golpes saírem da recarga, Foco,
    "Equipar melhores" (0,2 s), golpes pequenos até os 50% (onde ele fica imune) e a Sentença quando
    ele volta a sentir. Cerca de 1:30, contra 5:41 da comum. Se sobrar vida, a mesma luta segue a
    comum, já vestido. Só com os golpes do Arqueiro na barra (`SKILLS`).
  - **Sem as peças até o fim** (a 3ª tentativa; dono: "é melhor bater sem item? coloca isso como
    fallback"): sem vestir, a vida dele não cresce. Desvia até ela encolher (20 milhões ou 4 mecânicas)
    e segue em SEMI, desviando: 2:26 (o dono, na mão, 3:41).
  - **Ensaio** (01/01, Desafio 2, sem prêmio, com este script): 3 de 3 com o truque (1:31 a 1:36) e 1 de
    1 sem as peças. De Desafio 3 em diante ainda não foi visto.
  - **As peças** são o que não pode dar errado: a lista (lugar, nome com o refino, raridade e Poder)
    vai para `/data/slots/<n>/throne.json` **antes** de a primeira sair, e cada uma só sai da lista
    conferida de volta no corpo. Queda do jogo, reinício do keeper ou chave desligada no meio: a
    primeira coisa na volta é vestir. Faltou peça de combate: o herói fica na cidade, a mina, as
    masmorras e as cartas esperam, e o painel diz qual; com ela de volta, ele volta para a caçada.
    Faltou acessório: volta para a caçada e tenta de novo a cada 10 min. Nunca usa "Equipar e
    transferir" (destrói a peça). Um script de peças derruba o anterior: o que estourou o prazo do
    keeper segue na página, e um "Desequipar" atrasado tiraria a peça já conferida.
  - **No painel** (dono, 01/01: "não é melhor trazer os níveis/progresso pro painel?"): a próxima luta
    (chefe, Desafio da vez e quando) e, por chefe, quantos dos 50 Desafios já foram, lidos da tela do
    Trono a cada olhada e guardados em `throne.json`. O Desafio é sempre o da vez: o primeiro que
    falta. Com o prêmio já ganho e gente no grupo aberto do herói, o painel avisa logo, e não só na
    hora da luta seguinte.
  - **A viagem só acaba na caçada:** um pedido que estoura na volta é retomado (até 3 vezes). Desligar
    a chave no meio deixa a luta terminar, sem outra tentativa. O Trono não entra no meio de uma viagem
    das masmorras (`DungeonRunner.busy_reason`), nem elas no meio da dele.
- **Mercado (`MARKET_MODE=live`):**
  - **Lê pelo protocolo, age pela tela.** Os quadros do WebSocket que o cliente já recebe são
    decodificados com o esquema que a própria página baixa (`/assets/proto-gen-*.js`, envelope
    `wire_v2` com lote e LZ4). Book, minhas vendas, ordem criada/cancelada, venda feita, correio,
    saldo e pedras/chaves vêm por eles. O robô nunca monta mensagem de protocolo.
  - **Cadência (regra 15):** toda olhada lê o correio e o book. Movimento = carta no correio
    (vendeu, comprou, venceu, voltou, venda de item) ou ação no book (reposicionar, repor,
    recomprar): olha de novo em 2 min. Nada disso = mercado parado: o intervalo dobra (2 → 4 → 8 →
    15 min). O topo do book mexer sem pedir ação não conta.
  - **Ciclo:** fecha as janelas do jogo que o robô não usa (progresso offline da reconexão, popups
    de evento) pelo ✕ delas, confere a tela (AFK/modal/janela), reivindica tudo no correio, lê o
    Câmbio e Minhas vendas, reconcilia o livro e roda o motor. A trava (`guard.py`) confere, e
    depois cancela/posta até 6 ações.
  - **Preço (29/11):** a 1ª venda no topo - 1 e as seguintes em escada (+1% cada desde 30/11,
    era 2,5%; até a 7ª linha da página 1 e dentro da faixa da trava). Uma escada por tamanho de
    lote (30/11): o 1º de cada tamanho (5, 10, 15, 50) fica no topo da classe dele. Vende primeiro o lote mais
    caro que ainda dá lucro no preço do degrau (30/11); sem nenhum com lucro, o que pode pivotar. Tamanho
    da venda (13/12, estudo de 08 a 13/12): 10, 50, 10, 10, 5, 50, nessa ordem; sem um lote do
    tamanho, junta lotes do estoque com lucro no degrau (os mais caros primeiro, inteiros) num
    lote só com o custo médio. O estoque era 27 lotes de 5 em 31, e a venda de 5 é a que menos
    enche. A recompra é do tamanho do lote e sobe quando perde o topo (até 3 por olhada, teto na
    venda - 1); as 6 vagas de compra vão primeiro para os lotes maiores. Na alta, ou sem 3 dias de
    série, no máximo metade do cristal de giro fica vendido ou à venda.
  - **Salto na compra (08/12):** lance sem companhia (até 30💎 de rivais entre ele e 2,5% abaixo)
    não define o preço da compra nem o meio do book. Um lance solto de 10💎 a 800.000, com o resto
    a 710.201, levou a recompra a 800.001, e venderam 11💎 nela depois que ele baixou
    (`docs/mercado/plano.md`, seção 4b).
  - **Ordem cruzada (13/12):** o robô toma pelo "Trocar" do câmbio a venda de outro jogador
    abaixo do lance de verdade (ou vende no lance acima da venda de verdade, com cristal que tem
    lucro nele), até 50💎, uma por olhada, 2 por hora e 6 por dia, nunca de amigo nem fora de
    ±15% do meio. Só a ordem cruzada: tomar ordem justa para fechar recompra perde ~12% por 💎
    contra esperar (estudo). O "Trocar" abre o confirm do jogo; o robô só confirma se ele cita os
    mesmos números ("Você recebe … e paga …"), senão cancela. Sem resposta do jogo depois do
    confirm, o ciclo para e o livro não muda.
  - **Ordem em partes (28/12):** o jogo passou a deixar levar só uma parte da ordem de câmbio. Cada
    parte entra no livro na hora, e a ordem e o lote seguem abertos com o resto; painel, carteira,
    motor e trava usam o que ainda está no jogo. Quando ela acaba sem encher, o lote se divide: a
    parte fecha como vendida ou comprada e só o resto volta. O resto fora de 5/10/15/50 não é
    repostado (volta ao estoque), e sobra de menos de 5💎 completa a próxima venda
    (`docs/mercado/plano.md`, "Ordem em partes").
  - **Estudo do mercado (08/12, `study.py`, `study_report.py`):** só coleta, nada age no jogo.
    A cada olhada grava o book em `slots/<n>/study.db`, um arquivo à parte do `market.db`: cada
    ordem da 1ª à última vez vista, o nível de verdade de cada lado e quando sumiu. A cada 10 min
    a olhada abre também o Histórico (~3 s; "Últimas vendas" desde 28/12), que traz as últimas 100 vendas do mercado
    inteiro (sem nomes: o jogo os manda vazios), e as nossas ordens de câmbio vendidas entram com
    o comprador, tirado de "Minhas vendas". Retenção de 60 dias. Se a gravação falhar, avisa uma vez
    e o trading segue. Relatório (só leitura, com o keeper no ar):
    `docker exec <container> python -m app.market.study_report --db /data/slots/1/study.db --days 7`.
  - **Insígnias e núcleos:** só no Inventário do painel (o que há na bolsa). A rotina que seguia os
    preços deles (22 a 29/12) saiu: ver "Insígnias e núcleos" em `docs/mercado/plano.md`.
  - **Confirmação:** cada post só entra no livro quando o jogo devolve a ordem criada (com id);
    cada cancelamento, quando devolve o cancelado. Sem confirmação, o ciclo para e o próximo lê
    de novo antes de agir.
  - **Chaves e pedras (`materials.py`; 30/11, refeito em 20/12):** com a chave própria (dono,
    20/12: "sub rotina do mercado, com toogle nova"), a cada 30 min (10 faltando chaves), também nas
    olhadas em que o câmbio agiu, o robô busca a Pedra e as 4 chaves na vitrine, os pedidos de compra das 4 chaves e
    os próprios pedidos, e lê o histórico de vendas que o estudo grava (`study.db`, `tape`).
    - **Vitrine:** a busca limpa os filtros, põe a moeda em Ouro e ORDENAR em "Menor preço" (dono,
      20/12: "olhe o 'menor preço' antes de comprar chave e/ou vender pedra"). Sem conseguir
      ordenar e com mais anúncios do que a página traz, a cotação fica para a próxima olhada. Sem a
      vitrine da Pedra, nada de chave nem de Pedra; sem a vitrine de uma chave, ela não recebe
      pedido nesta olhada.
    - **Preços pelo histórico** (dono, 20/12: "temos definir tetos e pisos mais inteligentes, com
      base no historico. tbm não podemos cair em iscas"): vendas em ouro, com peso pela
      quantidade, sem as que ficam fora de metade a dobro da mediana por venda (o despejo de 98
      chaves a 10.000 num pedido, em 11/12, é uma venda só e não puxa nada). Pedra: mediana das
      últimas 72 h e a do dia, 24 h (7 dias se forem menos de 5 vendas). Chaves: as 4 juntas,
      mediana de 7 dias.
    - **Pedra à venda** (dono, 20/12: "deixa 30% das pedras na bag, pois agora o repair
      automatico do jogo, gasta pedra de encantamento"): fica a guarda na bolsa; o resto vai num
      anúncio em ouro, 1 abaixo do menor anúncio de outro jogador
      (o isolado mais de 10% abaixo da mediana dos 5 mais baratos não conta: a isca de 1 pedra).
      O preço fica entre 0,90 e 1,20 da mediana do dia, nunca abaixo de 50.000 (24/12: 6 pedras
      tinham saído a 644.999 atrás de um anúncio absurdo): menor anúncio abaixo da faixa, a pedra
      espera; acima, sai no alto da faixa. Sem anúncio de outro jogador, sai na mediana do dia.
      O anúncio do robô não é reposicionado: vence em 2 dias, as pedras voltam pelo correio e saem
      de novo no preço do dia (dono: "nao precisa reposcionar pedra"). De 10 a 20/12 a Pedra ficou
      fora da venda.
    - **Guarda das pedras** (dono, 21/12: "hoje entrou na bag 100. eu vendi 70 e fiquei com 30.
      desses 30 o keeper nao mexe nunca mais. é guarda. amanha entrou mais 500, eu vendo 70% e
      deixo a sobra guardada junto com os 30 de ontem"): um número gravado no livro (`meta`
      `stone_guard`) que cresce 30% de cada entrada. Entrada = bolsa + anunciadas pelo robô, menos
      as da olhada que gravou, mais o que os anúncios do robô venderam nesse meio (os fills). A
      pedra que sai (o reparo do jogo, o dono) não mexe na guarda, mas ela nunca passa das pedras da
      bolsa. A olhada com pedra talvez a caminho pelo correio (correio desta olhada não ficou limpo,
      anúncio do robô fechado depois dele, ou um anúncio contado na olhada anterior sumido do jogo
      sem o livro fechar) não grava: conta a entrada como se essa pedra ainda estivesse fora e vende
      menos. A 1ª guarda refaz a conta pelo livro desde a regra dos 30% (20/12 20:40 UTC); sem
      histórico, começa em 30% da bolsa e das anunciadas. O painel mostra "N pedras na bolsa, G na
      guarda, L à venda". Até 21/12 a conta era 30% de (bolsa + anunciadas) a cada olhada e a
      guarda ia esvaziando: na vaga 1 foram à venda 29 e depois 6 e 6 pedras dela.
    - **Chaves até 400** (dono, 20/12: "teto de 400 chaves no total. se eu gastar 50. tu compra
      mais 50. meta sempre 400 chaves"): as 4 somadas, bolsa + o que falta chegar dos pedidos do
      robô (eram 200). Chave cujo id na bolsa ainda não apareceu no protocolo não é comprada, mas
      conta para as 400. Bolsa + pedidos acima de 400 encolhem um pedido por olhada, e o total é
      conferido de novo antes de cada pedido ou compra.
    - **Preço das chaves** (24/12; dono: "não estamos conseguindo pescar chave nenhum nesse valor",
      "manualmente eu conseguia comprar chave a 90k cada", e o ok na proposta). O teto era 0,818 ×
      Pedra, que supunha 1 Pedra por chave: dava 72.802, e em 14 dias nenhuma chave saiu na vitrine
      abaixo de 88.000 (1.051 a 88-90 mil, 1.360 a 90-100 mil). A chave dá 0 ou 3 Pedras, 1,297 na
      média de 1.990 corridas; com a taxa, empata em 1,167 × Pedra.
      - **Teto:** 100.000 (`KEY_MAX`, só o dono sobe), sem passar de 1,167 × Pedra, com a Pedra na
        menor entre a mediana de 72 h, a de 24 h e o menor anúncio de agora.
      - **Vitrine primeiro:** anúncio até o teto é comprado, do mais barato para o mais caro (a
        única compra de anúncio alheio, G6; vendedor, preço, quantidade e total conferidos antes de
        COMPRAR). Sem vaga nas 400 ou sem ouro, pedidos nossos saem para abrir lugar, os mais
        baratos primeiro, se a troca traz 5 chaves ou mais (ou o pedido inteiro) ou se o anúncio é
        mais barato que o pedido. O anúncio é procurado de novo antes de o nosso pedido sair.
      - **Pedido:** a 90.000 (`KEY_BID`), até 50 de cada chave (`KEY_LOT`), 3% abaixo do teto, nunca
        acima da mediana das vendas das chaves nem do menor anúncio da mesma chave. Não segue o
        pedido dos outros. Acima do teto sai; com 1 h no book, sobe se está mais de 2% abaixo do
        preço de agora e cresce se cabem mais 20 chaves (o ouro chega aos poucos).
      - **Conferido na hora de agir:** o ouro que cada cancelamento devolveu de verdade e as chaves
        que ele soltou. Cancelamento que falhou não paga compra nem pedido: esse ouro seria o das
        recompras. Chave paga que ainda está no correio conta para as 400 até chegar à
        bolsa. O que a tela recusa (cancelar um pedido igual a um do dono, comprar um anúncio) fica
        de lado por 2 h, e o pedido clicado sem confirmação é achado depois em "Meus pedidos".
      - **Ritmo:** com 50 chaves ou mais faltando na bolsa, a olhada das chaves e o ciclo do
        mercado vêm a cada 10 min (eram 30); até 6 ações por olhada, sem começar outra depois de
        90 s. Cada olhada deixa uma linha no log (`materials look`): preços, ouro, bolsa, anúncios
        e o maior pedido dos outros.
    - **Chaves primeiro** (dono, 20/12, depois de nenhum pedido de chave desde 14/12): o ouro da
      carteira, fora o das recompras que esperam, é das chaves até as 400; o câmbio não abre compra
      nova (nem a do lucro em cristal) com o ouro que elas ainda vão usar ("ouro guardado para as
      chaves"), contado no teto. Olhada sem o preço das chaves não solta esse ouro, e depois de um
      reinício ele começa no máximo (40 mi) até a primeira que sabe; com 2 h sem saber, volta todo
      para o câmbio. Antes, o crédito dos lotes (que com o lucro em ouro nunca é gasto) entrava na
      reserva, o câmbio parecia sem ouro e o maior pedido de chave saía a cada olhada.
    - **Cérebro** (dono, 20/12: "usar as chamadas do cererbro pra entender, tbm, como dividir o
      dinheiro e comprar chaves"): `chaves.teto_fracao` só baixa o teto (de 1,167 × Pedra
      até 1,0), `pesca_fracao` (0,90 a 1,0) baixa o pedido de 90.000 e `ouro_fracao` (0,05 a 1,0; 1,0 = chaves
      primeiro) limita o ouro das chaves a uma fração do ouro total (livre + compras do câmbio +
      pedidos de chave). O cérebro vê o resumo da última olhada (`chaves_e_pedras`).
    - Só cancela anúncio ou pedido que ele criou (tabela `goods` do livro).
  - `MARKET_MODE=shadow` calcula e registra sem agir; `off` desliga as duas rotinas.
- **Masmorras:**
  - Chefe de chave (30/12): entra uma vez com MAX lutas e o jogo emenda uma chave na outra ("Chefe
    automático · luta 2 de 82"; chefe morto, "Voltando para a cidade em 4 s", a próxima). Antes o
    keeper saía e entrava de novo a cada chave: 28 s por chave na vaga 4 para uma luta de 11 s.
    Para no meio (chave desligada, hora da mina) pelo "Parar automático" do jogo, e a luta em
    andamento termina; o "Sair" no fim da luta travava a entrada seguinte. A janela de resultado do
    jogo diz por que a série acabou: derrota, alguém que saiu ou parou pela tela, ou luta não
    vencida sem o motivo na tela, desliga a chave; o resto (chaves daquela dificuldade no fim,
    queda) entra de novo com o que sobrou. A série que o dono começou à mão vira a viagem da rotina.
  - "Pular o Portal Vermelho nas chaves" (opção do jogo, 30/12): é do personagem, guardada no
    servidor do jogo, com dois botões que mexem na mesma coisa: Auto-Helper → Configurar → Farm, e a
    tela da masmorra de chave, em cima de "Entrar na masmorra". O keeper liga pela tela da masmorra
    quando a encontra desligada, avisa nos eventos e não desliga depois. Se um portal abrir mesmo
    assim, sai e entra de novo.
  - Masmorra em grupo: deixa o auto-masmorra encadear e só sai em Portal Vermelho.
  - Masmorras Dimensionais (aba própria do painel, Nv 351+; 03/12; as seis desde 20/12, dono:
    "ensina o keeper a fazer masmorra dimensional tbm. adiciona essas chaves nas contagens e no
    painel"): em grupo como as de cima (3 ondas e o chefe; o Ninho do Wyrm Estilhaçado, feito na
    tela no Nv 539, levou 41 a 52 s por corrida). Gastas depois das de Pedra, a mais alta
    primeiro (Cemitério dos Dragões Anciões, Fornalha da Brecha, Ninho do Wyrm Estilhaçado,
    Abismo do Eclipse, Observatório do Tempo Quebrado, Cripta Sem Eco), só com a porta aberta e
    com o herói no nível dos monstros (a entrada + 15, lido do selo "Nível" do HUD): a chave é
    gasta ao começar a corrida. As que ficam aparecem no painel ("Chaves na bolsa … (ficam: …)") e
    o aviso do fim diz por quê. Portal Vermelho: sai e entra de novo, como nas outras em grupo
    (dono: "se tiver portal vermelho, o keeper pula"), e conta em "Portais vermelhos pulados".
  - Mais de 3 min no chefe (5 min por corrida em grupo) sai sozinho.
  - Cada corrida vai para o livro (`dungeon_runs`: resultado, tempo, pedras ganhas).
  - **Em masmorra** é só com o contador do HUD ("luta X de Y", "corrida N"). O botão "Sair da
    caçada" aparece também na caçada comum: em 29/11 a rotina leu a caçada do dono em grupo como
    masmorra e tirou o personagem dela.
  - **Jogo reaberto no meio do auto-masmorra** (21/12, vaga 1: o deploy reabriu o jogo com 74
    chaves por gastar e a rotina parou em "não consegui sair da caçada: o botão Sair não
    apareceu"): o herói volta na masmorra com o "Sair" e sem o contador, e ela parece uma caçada
    fora dos atlas. Com a volta guardada (a viagem estava em andamento), a rotina espera ela
    acabar sem clicar em Sair, por até 10 min; depois sai como de uma caçada. O "Sair" que some
    entre a leitura e o clique não é erro (quem confere a saída é o HUD), e a saída que falha não
    apaga mais a volta guardada (era assim que a Fenda se perdia).
  - **Personagem numa caçada qualquer** (comum, Fenda, qualquer uma; dono, 30/11: "o robô precisa
    ser onipotente"):
    - com chave na bolsa: guarda de onde saiu (`/data/slots/<n>/hunt-return.json`, sobrevive a
      reinício), sai e gasta as chaves. A caçada fica guardada pelo atlas da aba dela: Caçadas,
      Fenda (desde 17/12) ou Domínios dos Soberanos (nível 601 em diante, desde 29/12: antes o líder
      do grupo ficava na cidade depois da mina); a que não está em nenhum dos três fica só como
      "caçada do grupo";
    - sem chave: segue caçando e a rotina desliga.
  - **Volta, quando as chaves acabam:** primeiro o botão "Ir para a caçada do grupo" do HUD (o
    herói volta para o grupo, onde ele estiver; espera até 5 s pelo botão). O jogo só mostra esse
    botão para quem não é o líder, com o líder online caçando noutra instância: o líder, ou quem
    volta com o líder fora da caçada (na mina, na cidade), vai para a caçada guardada (dono, 17/12:
    "voltar à última caçada"). 3 tentativas sem entrar: para e pede a volta pela tela remota. A
    mina volta do mesmo jeito.
  - **Começou na cidade e gastou chave:** o mesmo botão do grupo. Sem grupo, fica na cidade.
  - **Chave desligada no painel no meio da viagem** (dono, 30/11: "vou parar a masmorra, acompanha
    se ele volta pra caçada"): na masmorra de chefe a luta em andamento termina (a chave dela já foi
    gasta) e o herói sai; na de grupo sai na hora (o auto-masmorra seguiria gastando chave). Depois,
    a mesma volta para o grupo. Se o herói já estiver numa caçada, a volta só é esquecida.
  - **Fim (30/11):** acabaram as chaves (e o herói voltou, ou não tinha para onde voltar), a
    rotina desliga a própria chave. Ligada sem chave nenhuma, desliga na hora sem mexer no herói.
    Para gastar as chaves que o mercado comprar depois, é ligar de novo.
  - **Masmorra em grupo:** liga a chave "Auto-masmorra" da entrada antes de entrar. Ela é guardada
    no navegador e no perfil do keeper vinha desligada: em 29/11 a Colmeia fez uma corrida só.
  - **Sempre sozinho** (dono, 29/11: "nunca em grupo"). Com o dono líder do grupo, o botão
    principal é "Entrar com o grupo" e leva os outros membros junto. A rotina clica em "Entrar
    sozinho" (`.slDgSoloBtn`).
- **Janelas e fusão sem animação** em todos os slots desde 29/12 (`LIGHT_OPTIONS` em `app/game.py`):
  as opções "Animações dos menus" desligada e "Fundir sem animação" ligada, do próprio jogo, gravadas
  só no navegador do keeper.
- **Efeitos do jogo no "baixo"** em todos os slots (`GAME_FX_QUALITY`, padrão `baixo`; vazio não
  mexe). É a mesma opção das Configurações do jogo e só vale no navegador do keeper. No "alto" (o
  padrão no PC), com duas vagas e as masmorras, o ping foi a 11–25 s em 29/11.
- **Livro:** `/data/slots/<n>/market.db` (SQLite, 600).
  - O que guarda: lotes de cristal com custo, ordens do robô, ciclos com lucro, fills, decisões,
    série de preços e corridas de masmorra.
  - Na primeira leitura importa o capital de giro: a carteira inteira. Sem base desde 03/12
    (dono: "o keeper pode usar todo meu dinheiro"); era o saldo menos 100💎 + 30M de ouro.
  - Não se recupera por login e ainda não entra no backup do B2.
- **Env:**
  - `MARKET_MODE`: `off` por padrão;
  - `MARKET_EMAILS`;
  - `MARKET_GAME_USERS`;
  - `MARKET_FRIENDS`: padrão `acais`, nunca ultrapassado no book;
  - `MARKET_BASE_DIAMONDS` e `MARKET_BASE_GOLD`: padrão 0 (sem base). Acima de 0, esse tanto
    fica fora do giro. Os limites do robô são as 10 ordens de câmbio por lado (6 até 15/12) e as 400 chaves;
  - `MARKET_MIN_INTERVAL_S` (120) e `MARKET_MAX_INTERVAL_S` (900).
- **Laboratório:** ferramentas em `docs/mercado/lab/ferramentas/`.
  - O container descartável da imagem entra com a conta do dono num perfil novo.
  - A conta não pode estar aberta em outro lugar.

## Arquitetura

Um container, até 2 slots (`app/slots.py`):

- FastAPI (painel, API e noVNC atrás da sessão Google). O slot de cada requisição sai do e-mail da
  sessão, nunca de um id vindo do navegador.
- Por slot: supervisor asyncio (`app/supervisor.py` executa; `app/policy.py` decide, função pura),
  Playwright → Chromium em tela cheia (`--start-fullscreen`: o jogo fica com os 1280x720
  inteiros; F11 na tela remota alterna) num Xvfb próprio (slot 1 em `:99`, slot 2 em `:100`) e
  X0tigervnc (TigerVNC) só em `127.0.0.1` (5900, 5901). A ponte `app/vnc.py` liga o WebSocket
  `/vnc/ws` ao servidor VNC do slot da sessão, depois de conferir sessão e Origin.
- Tela remota: `/remota` é um visor próprio sobre o núcleo do noVNC (`app/web/remota.*`): barra
  compacta, rolagem sem roda, "segurar" o botão para arrastar, Esc, qualidade nítida/rápida,
  ajustar/1:1, tela cheia e reconexão. A UI padrão do noVNC fica de reserva em `/vnc/padrao`.
  Por que TigerVNC e não x11vnc, com as medições: `docs/tela-remota.md`. Em resumo: XDAMAGE em vez
  de varrer o framebuffer, quadros sem esperar pedido (a taxa não depende dos 230 ms de ida e
  volta até o jogador) e teto de `VNC_FRAME_RATE` quadros/s (30).
- Contas do jogo: o jogador cadastra pelo painel. A senha fica no volume cifrada com Fernet, e a
  chave (`DATA_KEY`) fica só no arquivo de segredos da hel1. Para o dono, o
  `GAME_USERNAME`/`GAME_PASSWORD` do arquivo de segredos aparece como mais uma conta na lista
  (id fixo `servidor`, não sai pelo painel). Sem escolha gravada, o dono usa essa conta.
- O supervisor relê a conta ativa a cada ciclo. Na troca, o `SlotManager` segura o laço do
  supervisor (`Supervisor.hold`) enquanto fecha o navegador, apaga o perfil e grava a conta nova.
  Se o perfil não sai do disco, a troca falha (503) e a conta anterior continua.

Sinais, todos passivos:

- **WebSocket do jogo:** eventos CDP. Mais de 30 s sem quadro do servidor = conexão em dúvida; mais
  de 90 s = recarrega.
- **DOM:** a sonda só lê. `.slScreen.slAuth` é login, `.slScreen.slBlock` é bloqueio e
  `#game canvas` é jogo.
- **Sonda sem resposta:** acontece com a CPU no teto (em 04/11/2026, 2,08 de 2 núcleos e 82% dos
  períodos estrangulados). Se a tela era de jogo e o WebSocket continua mandando quadros, a tela
  continua sendo de jogo. Antes ela virava "carregando", a fase pulava jogando ↔ abrindo a cada
  poucos segundos e o jogo era recarregado depois de 90 s.
- **Textos dos bloqueios:** vêm do arquivo de textos que o próprio jogo baixa
  (`/locales/pt-BR/core.<hash>.json`; até 28/12, `auth.json` e `errors.json`). Assim não quebram se o texto mudar.

Estado em `/data` (arquivos com permissão 600):

- `slots.json`: quem ocupa cada vaga.
- `sessions.json`: hash das sessões do painel.
- `access.json`: pedidos de acesso (hash do token do link) e acessos liberados, com prazo.
- `slots/<n>/`: `state.json` (chave, motivo e últimos 200 eventos), `profile/` (perfil do Chromium)
  e `accounts.json` (contas do jogo com senha cifrada, mais qual está ativa). O `credentials.json`
  de antes (um caçador por vaga) vira a conta ativa no `accounts.json` no primeiro boot.
- O layout de antes dos slots (`/data/state.json` + `/data/profile`) vira o slot 1 do primeiro
  e-mail de `ADMIN_EMAILS` no primeiro boot, com eventos e token do jogo preservados.

## Desenvolvimento

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -r requirements-dev.txt
.venv/Scripts/python -m ruff check . && .venv/Scripts/python -m ruff format --check .
.venv/Scripts/python -m mypy app && .venv/Scripts/python -m pytest -q
```

O navegador real (`app/game.py`) é validado no container, não por mock. Imagem local (Docker via
WSL):

```bash
wsl -e docker build -t leveling-keeper:local .
```

## Produção (hel1)

- **Repo:** `github.com/muhbianco/leveling` (a pasta local se chama `leveling-keeper`). Clone na
  hel1 em `/usr/src/leveling`, só para rodar os scripts de `infra/`.
- **Stack e imagem:** stack `leveling`, serviço `leveling_keeper`, rede `chatbot-net`, imagem
  `muhrilobianco/leveling-keeper:<sha12>`.
- **Deploy:** push na `main` = deploy (Woodpecker: `.woodpecker/ci.yaml` → `deploy.yaml` →
  `infra/deploy.sh`).
- **Volume:** `leveling_data` fica **fora do backup B2** de propósito. É só perfil, chave, eventos e
  credenciais cifradas; um login novo recupera tudo.
- **Env da stack:** `LEVELING_TAG`, `GOOGLE_CLIENT_ID`, `ADMIN_EMAILS` (o dono primeiro),
  `PLAYER_EMAILS` e `PLAYER_PHONES` (`email=telefone`, vírgula). `OWNER_SLOTS` (vagas do dono no
  mesmo login, 1 ou 2) fica fixo no `infra/docker-stack.yml`, como `MAX_SLOTS` e `DIRECT_SLOTS`. Mudar jogadores ou telefones:
  `portainer-stack-update.py --stack leveling --yaml ... --set-env PLAYER_EMAILS=...` (reinicia o
  container; as instâncias ligadas voltam sozinhas).
- **WhatsApp do pedido de acesso:** `install-secrets.sh --wuzapi` copia `WUZAPI_BASE_URL` e
  `WUZAPI_SESSION_TOKEN` de `/root/.megapromooz-wuzapi.env` para o arquivo de segredos (sem
  pedir nada; o token de admin não é copiado). O app relê o arquivo a cada envio.

### Primeira vez

1. **Google Cloud:** cliente OAuth "Leveling Keeper" (tipo Web) com redirect
   `https://leveling.muhbianco.com.br/auth/callback`. Se a tela de consentimento estiver em
   "Testing", inclua o e-mail do dono como testador.
2. **Woodpecker:** ativar `muhbianco/leveling` (Trusted → Volumes) e rodar o pipeline da `main`.
   O passo `build` publica `muhrilobianco/leveling-keeper:<sha12>`. O `deploy` falha até a stack
   existir; é esperado.
3. **Clone e segredos na hel1** (o script pergunta cada valor sem eco; Enter mantém o atual; a
   `DATA_KEY` é gerada sozinha, uma vez):
   ```bash
   git clone https://github.com/muhbianco/leveling.git /usr/src/leveling
   bash /usr/src/leveling/infra/install-secrets.sh
   ```
4. **Criar a stack** com o sha12 do passo 2:
   ```bash
   python3 /usr/src/hel1-ops/scripts/portainer-stack-update.py --stack leveling --create \
     --yaml /usr/src/leveling/infra/docker-stack.yml \
     --set-env LEVELING_TAG=<sha12> --set-env GOOGLE_CLIENT_ID=<id> \
     --set-env ADMIN_EMAILS=<email do dono>
   ```
   Daí em diante, push na `main` faz o deploy sozinho.

### Operação

| Tarefa | Como |
|---|---|
| Cadastrar, trocar ou remover contas do jogo | o próprio jogador, em "Contas do jogo" no painel (a ativa não sai; trocar antes) |
| Conta recusada com "já está ativa na outra instância" | quem está com ela ativa troca de conta na própria instância |
| Trocar a senha do dono (arquivo) ou o segredo Google | rodar `install-secrets.sh` de novo; o app relê sozinho |
| Garantir a `DATA_KEY` sem perguntar nada | `install-secrets.sh --ensure-data-key` (nunca troca uma existente) |
| Liberar a vaga de alguém | o próprio jogador em "Apagar minha instância"; tirar o e-mail de `PLAYER_EMAILS` só para de rodar a instância |
| Liberar ou tirar o painel compartilhado de alguém | mover o e-mail entre `ADMIN_EMAILS` e `PLAYER_EMAILS` (o dono fica sempre primeiro em `ADMIN_EMAILS`) |
| Pedido de acesso sem WhatsApp | conferir `PLAYER_PHONES` do dono da instância e os `WUZAPI_*` do arquivo; o evento do dono diz qual foi ("sem WhatsApp cadastrado", "o WhatsApp falhou"…) |
| Liberar a vaga da 2ª conta do dono | o dono, na aba da 2ª conta, "Apagar esta 2ª conta" |
| Rollback | `infra/deploy.sh <sha12 anterior>` (com `PORTAINER_STACK_UPDATE` apontando para o script). Uma imagem de antes da 2ª conta (antes de 21/12) deixa a vaga extra parada e ocupada (e-mail `extra:` fora da lista); para liberar a vaga, apagar a 2ª conta antes do rollback. Uma imagem de antes das ordens em parte (antes de 29/12) dá por inteira a ordem de câmbio que já trocou uma parte: antes do rollback, com o mercado ligado, cancelar no jogo as ordens do robô que mostram "Vendido: x de N", esperar o evento de cada uma no painel (a versão nova fecha a parte certa no livro) e só então desligar o mercado e trocar a imagem. Para antes do acesso compartilhado: **primeiro** deixar só o dono em `ADMIN_EMAILS` (a imagem antiga dá a conta do arquivo de segredos a todo admin), depois trocar a imagem |
| Desligar tudo | `docker service scale leveling_keeper=0` (religar com `=1`) |
| Medir consumo | `docker stats $(docker ps -q -f name=leveling_keeper)`. uma vaga leva o teto inteiro (WebGL em software sem limite de quadros) e ~750 MB; limite 3,75 CPU / 5 GB desde 02/01/2027, para 2 vagas (com 3 eram 4,5 / 6; com 4, 5,5 / 7; `infra/docker-stack.yml`) |
| Logs | `docker service logs leveling_keeper`. Nunca contêm senha; o login loga só o tipo do erro |
