# Rotina de mercado dentro do keeper — plano

Escrito em 29/11/2026. Fontes:

- **Sessão "trade 1" do claude.ai:** 21/11 15:15 → 29/11 08:40 BRT, 165 mensagens, 2.935 execuções
  de JS na aba do jogo. Foram lidas as regras, a memória "Leveling Idle Cambio", o `rt.js` e os
  resultados de cada execução.
- **Código do keeper:** `3db32fd`, o que está no ar.
- **Esquema do protocolo do jogo:** decodificado do bundle público (`proto-gen-*.js`), em `lab/`.

**Laboratório ao vivo:** 29/11, 11:10–11:22 BRT, com a conta do dono num container descartável na
hel1, só leitura. O resultado está na seção 2b e em `lab/amostras.json`. As ações (postar e
cancelar) ainda não foram testadas pelo robô.

## 0. Resumo das decisões

1. **Só a conta do dono.** Liga com três condições ao mesmo tempo:
   - o e-mail do slot está em `MARKET_EMAILS`;
   - o caçador ativo está em `MARKET_GAME_USERS`;
   - o slot está jogando.

   Se o dono assume o jogo no PC, o keeper sai e o mercado para junto: "enquanto o jogo estiver no
   keeper, a rotina roda".
2. **Lê pelo protocolo, age pela interface.** O keeper já escuta os quadros do WebSocket do jogo.
   Passa a decodificar, de forma passiva, as mensagens de mercado, correio e inventário: book
   inteiro, ordem criada ou cancelada com id, venda com valor exato e correio que chegou. As
   ações continuam sendo cliques no DOM, o mesmo caminho do jogador e do `rt.js`. O keeper nunca
   monta mensagem de protocolo à mão.
3. **Motor determinístico + Claude como conselheiro.** A rotina de 2 em 2 min a 15 em 15 min
   (correio, reposicionar, vender pedra) é código puro e testável. O Claude (API, Opus 5.5) entra
   só nas decisões de julgamento:
   - quantos lotes de cada tamanho;
   - declarar pivô;
   - teto das chaves;
   - relatório e perguntas pelo painel.

   Toda saída do Claude passa por esquema JSON e por uma trava em código antes de virar clique.
4. **Trava dura (guard) em código.** Ela vale acima de qualquer plano, inclusive do Claude:
   - nunca vender cristal abaixo do custo, salvo pivô (seção 4b);
   - nunca mexer no que não foi o robô que criou;
   - nunca aceitar ordem de outro, salvo chave barata na vitrine (seção 4b);
   - nunca gastar mais do que há na carteira. A base de **100💎 + 30M de ouro** acabou em
     03/12 (seção 4b): a carteira inteira é giro, dentro das 6 ordens por lado e das 200
     chaves.
5. **API com teto de ~US$ 70/mês** (dono, 29/11 à noite: "só precisa do cérebro quando realmente
   precisar. O script dá conta do grosso"). Usa a mesma chave da api-agents e do study-bot. Ela é
   copiada para o keeper do lado da hel1, sem passar pelo Claude.
   - O cérebro só é chamado por gatilho (seção 7), nunca a cada olhada.
   - O teto é duro, em código: US$ 2,30/dia e US$ 70/mês, contados pelo `usage` de cada resposta.
     Acabou o dia, o script segue sozinho, como já faz hoje.
   - O custo do dia aparece no painel. A trava de disparo continua: no máximo 60 chamadas por hora.
   - O crédito é o mesmo da api-agents dos clientes (~US$ 200/mês): sobram ~US$ 130 para ela.
6. **Sombra antes de valer.** O modo `shadow` calcula e registra tudo sem clicar. Ele roda 24–48 h
   comparando com o que a trade 1 faria, antes do modo `live`.
7. **O que muda na linha do keeper.** Hoje ele "só fica conectado: nenhum script injetado e nenhum
   clique dentro do jogo". Para a conta do dono isso muda. Continua valendo:
   - sem disfarce;
   - sem forjar header, UA ou fingerprint;
   - sem simular presença;
   - sem responder anti-AFK.

   Ver seção 1.

## 1. Escopo e limites

**Entra no v1:**

- câmbio cristal↔ouro (book);
- correio do mercado;
- venda de Pedra de Encantamento na vitrine;
- pedidos de compra de pedra e de chaves ("pescar chave barata");
- livro de lotes e lucro;
- card no painel.

**Fica de fora do v1 (só com pedido):**

- rodar masmorra (o `dg.js` da trade 1);
- vender equipamento;
- sombras;
- comprar anúncio de vitrine de outro jogador, **exceto as 4 chaves de pedra abaixo do teto**
  (seção 4b);
- Recompensa Diária (nunca);
- essência.

**Regra 16 ("evitar comportamento de bot").** É lida como cadência contida, para não martelar o
servidor. Não é disfarce. Na prática:

- Os cliques são `element.click()` disparados no DOM pela página (`isTrusted=false`), como no
  `rt.js`. O jogo só conta presença com evento `isTrusted` (lido do cliente em 02/11), então a
  rotina não "parece" um jogador ativo e não segura sessão por presença.
- Mouse e teclado do Playwright (eventos confiáveis) não são usados.
- Nada de atraso aleatório "humano" para enganar detecção. As pausas existem porque a interface
  precisa delas.
- AFK ou modal estranho: a rotina **para e avisa**, como a trade 1 fazia ("Anti-AFK: nunca clico").
  Em 8 dias de trade 1 com cliques sintéticos: **0** AFK.

**Risco de conta.** Não se sabe se o jogo proíbe automação de mercado. A conta é a principal do
dono. A decisão de rodar é dele. A condição combinada com o dev (Jumpy, 06/11) continua: **sem
troca de itens ou gold entre as contas do keeper**. O robô nunca toma ordem de ninguém. Ele só
posta, então um jogador do keeper pode até levar uma ordem nossa, mas o robô nunca negocia direto
com Acais ou Erudhir.

## 2. O que a trade 1 ensinou (laboratório offline)

### Mecânica do câmbio

- **Dois lados simétricos.** "Anunciar Diamante" é vender cristal por ouro (ask). "Anunciar
  Ouro" é oferecer ouro por cristal (bid). O preço é por 💎.
- **O lote sai inteiro.** A contraparte leva a ordem toda: "a ordem só casa com o tamanho exato".
  Por isso as paredes de 100 não competem com lote de 5/10, e um lote de 50 só enche com quem quer
  50. **Mudou em 28/12:** quem aceita pode levar só uma parte (seção da F2, "Ordem em partes").
- **Garantia.** Cada ordem do book, compra ou venda, prende 1💎 de garantia (`deposit` no
  protocolo).
- **Sem taxa.** O câmbio não cobra. A vitrine cobra 10% (`sale_fee`).
- **Página 1 = 10 linhas por lado** (o `cp()` da trade 1 lê 10). O protocolo devolve o book
  inteiro (`MarketExchangeBookResult.listings`, `truncated`).
- **Onde aparece o fill:**
  - **Minhas vendas → ENCERRADOS:** cada ordem fechada com contraparte e valor ("10 Diamante /
    vendido para Milkerr / 5.079.600").
  - **Correio:** o dinheiro chega como "Venda no Mercado: Diamante" e precisa ser reivindicado.
- **Correio misturado.** Recompensa Diária e itens devolvidos dividem a caixa. Com Recompensa
  pendente, "REIVINDICAR TUDO" pegaria a Recompensa. A trade 1 resolveu assim: reivindicar só as
  linhas Mercado/Devolução (regra 17 vale mais que a 19).
- **Badge do SOCIAL.** Pode ser da Guilda. O número do Correio está no item do menu (ou em
  `MailPush.count.unclaimed`).
- **Ordens expiram** (`expires_at_ms`). Vitrine e pedido de compra: 2 dias.

### Chaves e pedra

Lido da tela de drops pela trade 1 em 21–22/11. Confirmado no laboratório para as 4 chaves
(seção 2b).

- **Ogro Tirano e Matriarca Tumular dão o mesmo pacote.**
  - 25% por vitória de Pacote Épico (3 Pedras + 2 épicas).
  - Na 3ª vitória sem pacote, ele vem garantido.
  - **Piso:** 1 pedra/chave.
  - **Média:** 1/(0,25·1 + 0,1875·2 + 0,5625·3) = 0,432 pacote/chave ≈ **1,30 pedra/chave**.
- **Ninho da Tormenta (capa):** 4%/vitória, pity 30. É aposta, não piso.
- **Teto da chave pelo piso, com a taxa da vitrine e margem m:**
  `chave_max = P_pedra × 0,9 × 1 / (1+m)`. Com m = 10% dá **0,818 × P_pedra**. Com a pedra a
  195k (27/11): ~159k. Bate com "antes pagávamos até 150k".
- **Preço de venda da pedra (regra da trade 1):** 1 abaixo do anúncio onde a vitrine soma 150
  pedras. Piso: 150k e `custo ÷ 0,9`.

### Mercado

- O cristal subiu de ~470k (21/11) para ~705k (29/11) no menor ask de lote ≤ 30.
- Spread dos lotes pequenos: 9–18%.
- Madrugada quase parada.
- Baleias põem paredes de 100 (ds_, dreiqq, lost-from-light).

### Resultado da trade 1

- Câmbio acumulado ≈ **+105M** de ouro, com a base de cristal preservada.
- Pedras das chaves: dezenas de milhões. Exemplos:
  - 21/11: +9,1M (Matriarca);
  - 23/11: ~+12,5M (Ogro);
  - 27/11: 212 pedras por ~37,2M líquidos.

### O que quebrou

- **Quase toda parada veio da ponte claude.ai↔Chrome:**
  - extensão desconectada;
  - turno interrompido;
  - aba recarregada (pedia para reinjetar o `rt.js`);
  - noite inteira parada.

  O keeper elimina isso: a página é dele.
- **Interface, em ~2.900 execuções:**
  - "cotação diferente da esperada" 3× (a checagem barrou);
  - ordem não achada 4×;
  - modal ausente 2–3×;
  - botão ausente 6×;
  - dock ausente 2×.
- **Janela do usuário aberta: 312 ciclos.** Receptáculos, Guilda, Exército, Forja… A rotina
  pausou certo.
- **Modais desconhecidos:** sobretudo aviso de Guerra de Times e modal de anúncio que ficou
  aberto.

### Estado herdado (laboratório, 11:15 de 29/11)

- **Saldo:** 38,5M de ouro e 323💎.
- **Nenhuma ordem de câmbio aberta.** Os 4 asks da trade 1 aparecem como **cancelados** em
  ENCERRADOS: 50@704.999, 20@718.996, 10@718.001 e 5@720.701, cancelados depois das 09:09.
  Os lotes (custos 659.999, 673.996, 673.001 e 675.701) voltaram para o cristal livre.
- **Anúncios ativos (4/50) são do dono:** Essência da Destruição Celestial ×2 (19💎), Insígnia de
  Comandante ×2 (530k) e a sombra Louva-a-deus Imperial (10💎). O robô **não** toca.
- **Pedidos de compra abertos:** 0/20.
- **Chaves na mão:** Rei da Ruína 180, Imperatriz Louva-a-deus 69, Exército do Monarca 49,
  Colmeia Rubra 37, Capitão Amaldiçoado 31. **Nenhuma das 4 de pedra.**
- **Pity das 4 chaves de pedra:** Ogro 0/3, Matriarca 1/3, Colosso 0/3, Minotauro 1/3.

## 2b. Laboratório ao vivo (29/11)

**Como foi feito:**

- **Ambiente:** container descartável da imagem do keeper (`3db32fd`), com teto de 2,5 núcleos como
  o slot, perfil novo e o arquivo de segredos montado só leitura.
- **Entrada:** login com senha em ~15 s; depois do reinício, retomada pela sessão sem senha.
- **Ações no jogo:** só navegação e leitura, por cliques sintéticos. Nada foi postado,
  cancelado, reivindicado ou comprado.
- **Limpeza no fim:** container removido, perfil (com o token) e quadros apagados com `shred`. O
  slot 1 de produção ficou desligado o tempo todo.
- **Ferramentas:** `lab/ferramentas/` (script do container, envio sem corrida, decodificador).

**Protocolo (confirmado ao vivo):**

- **Quadro do servidor:**
  - começa com byte ≠ 0: é `ServerMessage` protobuf cru;
  - `00 03`: LZ4 em bloco (varint do tamanho + dados);
  - `00 01`: lote de subquadros com prefixo varint;
  - `00 04`/`00 05`: estado de entidades, fora do interesse.

  O book, "minhas vendas" e o histórico chegam em lote LZ4 (8–11 KB). O decodificador do keeper
  precisa abrir esse envelope. São ~30 linhas, como o `sj`/`Die` do cliente (já validado no
  laboratório, em Python).
- **Book inteiro em `market_response.exchange_book`:** 137 ordens, 54 vendas e 83 compras.
  - **Venda (ask):** `currency=GOLD`, `offer_currency=DIAMOND`, `quantity` = 💎 oferecidos,
    `total` = ouro pedido.
  - **Compra (bid):** `currency=DIAMOND`, `offer_currency=GOLD`, `quantity` = ouro oferecido,
    `total` = 💎 pedidos.
  - **Preço por 💎:** `total/quantity` (ask) ou `quantity/total` (bid).
  - Cada ordem traz `id`, `seller_name`, `created_at_ms`, `expires_at_ms` e `mine`.
- **Ordem de câmbio dura 24 h.** O formulário do câmbio não tem escolha de duração. O motor
  precisa renovar antes de vencer (ou tratar a devolução).
- **A tela agrupa ordens iguais** do mesmo jogador ("×3"). A página 1 tem 10 linhas por lado e
  setas ‹ ›. O protocolo traz cada ordem separada.
- **`MarketConfig` real:**
  - `order_limit` = 20 pedidos de compra;
  - `listing_limit` = 20, `vip_listing_limit` = 50 (a conta tem 50) e
    `expanded_listing_limit` = 100 por 10M de ouro;
  - `diamond_deposit` = 1;
  - `sale_fee` = 0,1;
  - `durations_hours` = 6/12/24/48;
  - câmbio: ouro 1.000–2.000.000.000, 💎 1–1.000.000;
  - `page_size` = 24.
- **Confirmações com id:**
  - `MarketCreated` traz o anúncio completo;
  - `MarketCanceled` traz `id` e `to_mail`;
  - `MarketOrderDone` e `MarketOrderCanceled` (com `refunded`) servem para pedido de compra.
- **Correio estruturado.** Exemplo de entrada: `kind=market`,
  `subject_key=mail:subject.market_sale`, params total/fee/deposit/item/qty. O total histórico
  da caixa: 1.386 entradas.
- **`history` = as últimas 100 vendas do mercado inteiro** (câmbio, itens, chaves), com preço e
  hora. Serve de cotação.
- **Volume de quadros:** ~5 mil quadros de lote em 7 min de jogo. O filtro por campo é
  obrigatório.

**Interface e tempos** (teto de 2,5 núcleos, CPU do container a 250% e 99% dos períodos
estrangulados pelo WebGL em software):

| Passo | Tempo |
|---|---|
| abrir o Mercado | 0,9–1,5 s |
| Câmbio, os 2 lados + página 2 | 6,2 s |
| Pedidos de compra (abertos + meus) | 8,9 s |
| Vitrine, 2 buscas | 8,3 s |
| Histórico | 3,0 s |
| volta completa | 28 s |

- **Timeouts:** 30 s por passo e 120 s por ciclo.
- **No login abre a janela "Jornal"** (`.slPanel-news`). A trade 1 tratava qualquer janela aberta
  como "do usuário" e pausava. O keeper fecha as janelas do sistema conhecidas quando ninguém está
  na tela remota.

**Mercado às 11:17:**

- **Câmbio:** melhor ask de lote ≤ 30 = 718.000 (nawkz, 9💎). Melhor bid = 650.000 (parede do
  torazinho, 6 × 30💎). Spread de ~68k (9,5%).
- **Pedra de Encantamento:** menor anúncio em ouro = **250.000** (leozinho, ×212). Os outros
  estão a 270–295k. Há anúncios a "1" por unidade (outra moeda, ou só oferta): a cotação filtra
  por `currency=GOLD`.
- **Pedidos de compra de chave** de outros jogadores:
  - Ogro Tirano a 175k (×200) e 170k (×50);
  - Minotauro a 225k (×60);
  - Matriarca Tumular: nenhum pedido; na vitrine, 420k (×141).

**As 4 chaves de pedra** (tela de masmorras):

| Chave | Rank | Pacote a cada vitória (25%, garantido em 3) |
|---|---|---|
| Ogro Tirano | Pesadelo, Nv 141 | Épico (Luvas/Botas) + 3 Pedras |
| Matriarca Tumular | Pesadelo, Nv 191 | Épico (Cinto/Capa) + 3 Pedras |
| Minotauro do Labirinto | Infernal, Nv 241 | Lendário (Arma/Luvas) + 3 Pedras |
| Colosso Glacial | Monarca, Nv 291 | Lendário (Peitoral/Capacete) + 3 Pedras |

Com a pedra a 250k:

- **Teto pelo piso** (1 pedra/chave, taxa de 10%, margem de 10%): **~205k por chave**.
- **Pela média** (1,3 pedra/chave): ~265k.
- A peça Lendária do Colosso e do Minotauro tem valor à parte, e o teto não conta com ela.

O Ogro a 175k nos pedidos alheios está abaixo do teto. A Matriarca a 420k e o Minotauro a 490k
na vitrine estão muito acima.

## 3. Protocolo do jogo (o que dá para ler sem clicar)

Do bundle público (`lab/market-mail-proto.txt`, `lab/envelope-campos.txt`,
`lab/inventory-proto.txt`). O `ServerMessage` carrega, entre outros:

| Campo do envelope | Mensagem | Para quê |
|---|---|---|
| 210 `market_response` | `MarketResponse` | book inteiro (`exchange_book`), minhas ordens (`MarketMyListings`), criada/cancelada (com id), preço médio (`MarketPriceHintResult`), configuração (`MarketConfig`) |
| 211 `market_push` | `MarketPush` | `sold` (listing_id, quantidade, total, taxa, líquido, garantia) e `order` (pedido de compra que encheu, com quantidade, total e reembolso) **em tempo real** |
| 200/201 `mail_*` | `MailPage`, `MailPush` | o que chegou (ouro, 💎, itens, tipo) e quantos não reivindicados |
| 60 `inventory_delta` | `InventoryDelta` | pedra e chave entrando ou saindo da mochila, com `def_id`, `qty`, `locked`, `equipped_slot` |
| 9 `character_patch` | `CharacterPatch` | saldos (a confirmar no laboratório) |

`MarketConfig` traz `order_limit`, `listing_limit`, `diamond_deposit`, `sale_fee`,
`exchange_*_min/max` e `durations_hours`. Os limites do jogo saem daí, não de número chutado.

**Por que isso importa:**

- Fill exato por id: o livro de lotes fecha sem parsear texto.
- Fill na hora, sem abrir o correio de 2 em 2 min.
- O robô sabe quais ordens criou: guarda o `listing_id` que volta no `MarketCreated` logo depois
  do próprio clique.
- O book vem inteiro, não só a página visível.

**Como ler sem pesar:**

- Abre o envelope `wire_v2` (lote `00 01` e LZ4 `00 03`; seção 2b). Despreza os quadros de
  entidades (`00 04`/`00 05`).
- Só decodifica a mensagem inteira quando o primeiro campo depois do `request_id` é 9, 60, 200,
  201, 210 ou 211. Os quadros de mundo, que são a maioria, passam direto.
- Os descritores saem do próprio bundle que a página baixa. A troca de versão do jogo entra
  sozinha.
- Se a decodificação falhar, a rotina fica só-leitura pelo DOM e pausa as ações.

**Por que não mandar mensagem pelo protocolo:**

- pularia a validação do cliente;
- seria outro tipo de automação, mais fácil de distinguir de um jogador;
- erro de campo vira ordem errada sem a tela de confirmação.

As ações ficam na interface, com a checagem de "SUA COTAÇÃO" e "RESUMO" antes de confirmar
(como no `rt.js`).

## 4. Arquitetura no keeper

```
app/market/
  wire.py      envelope wire_v2 do cliente: lote 00 01, LZ4 em bloco 00 03 (sem dependência)
  feed.py      quadros WS -> eventos tipados (BookSeen, OrderCreated/Canceled, Sold, OrderFilled,
               MailArrived, InventoryChanged, ConfigSeen); filtro barato por número de campo
  proto.py     descritores do bundle -> classes protobuf (pacote `protobuf`, oficial)
  ui.py        ações pela interface: post, cancel, collect, new_request, cancel_request, sell_item,
               open_market/close; port do rt.js com seletores num lugar só e textos do locale
  ledger.py    SQLite em /data/slots/<n>/market.db (WAL): lots, orders, fills, decisions,
               llm_calls; fills só por append
  engine.py    função pura (como policy.py): estado + book + regras -> plano de ordens
  guard.py     função pura: plano -> plano permitido + motivos de recusa
  brain.py     Claude (API nativa): alocação, pivô, chaves, relatório; JSON com esquema
  runner.py    laço por slot: cadência, condições de rodar, execução com reconciliação
```

### Integração com o que existe

- **`GameDriver` (`app/game.py`):** o `_on_frame` hoje só marca sinal de vida. Passa a entregar
  o payload binário ao `MarketFeed` do slot, quando o mercado está liberado nele.
- **Página compartilhada:** um "empréstimo da página" (lock no driver):
  - a ação do mercado pega o lock;
  - `reload`/`close` do supervisor cancelam quem está com ele;
  - a ação cancelada no meio vira "resultado desconhecido" e é reconciliada antes de qualquer
    ação nova.
- **Quando o runner roda:**
  - o supervisor está em `jogando`;
  - ninguém está na tela remota (`viewers == 0`): tela remota é modo manual, o mercado pausa;
  - não há janela do usuário nem modal desconhecido aberto;
  - a conta ativa está em `MARKET_GAME_USERS`.
- **Painel:**
  - **Card "Mercado"** (só para o dono e só com o mercado liberado): chave própria
    off/shadow/live, lucro do dia e acumulado, lotes, ordens, últimas decisões e eventos,
    "pausar".
  - **Pergunta livre** ("como estamos de lucro?"), respondida pelo Claude com o livro.
- **Config (Env da stack):** `MARKET_EMAILS`, `MARKET_GAME_USERS`, `MARKET_MODE`
  (`off|shadow|live`), `MARKET_BASE_DIAMONDS` (100), `MARKET_BASE_GOLD` (30000000),
  `MARKET_LLM_MODEL` (padrão `claude-opus-5-5`), `MARKET_LLM_MAX_CALLS_HOUR` (60, trava contra
  disparo; não é teto de gasto).
- **Segredo:** `ANTHROPIC_API_KEY` no arquivo de segredos do keeper, relido a cada uso como os
  outros.
  - O `install-secrets.sh --anthropic` pede a chave sem eco. A api-agents tem a chave inline no
    YAML, não no Env, e não há de onde copiá-la.
  - O valor nunca passa pelo Claude nem aparece em log.
  - Os processos filhos (Chromium, Xvfb, VNC) recebem só uma lista fechada do ambiente
    (`app/procenv.py`).
- **Dependências novas:**
  - `protobuf`: decodificar o protocolo do jogo com o esquema dele;
  - `anthropic`: SDK oficial, a mesma versão da api-agents;
  - SQLite já vem com o Python.

### Ciclo

1. **Passivo, contínuo, sem clique:** o feed atualiza o estado (fill, correio, inventário).
2. **Correio:** houve venda ou devolução → espera 30–60 s para juntar → reivindica (tudo, ou só
   Mercado/Devolução se houver Recompensa Diária).
3. **Book:** abre o mercado e lê o book (o protocolo entrega) a cada 10 min no padrão. Sobe para
   2 min depois de um fill e volta até 15 min com o mercado frio (regra 15). Motor → guard →
   ações. Fecha o mercado.
4. **Materiais:** pedra entrou na mochila → anuncia 100% no preço de agora (regra 13). Devolução
   → reanuncia. Uma vez por hora, revisa os pedidos de compra de pedra e chave.
5. **Cérebro:** a cada 60 min, ou quando o motor pede (pivô, conflito de regra, mudança de
   regime), Claude revisa a alocação. Sem resposta, vale o plano anterior.

## 4b. Regras fechadas com o dono (29/11)

Esta seção **vale acima** da tabela da seção 5 e do guard quando os dois discordarem.

### Capital

- **Sem base desde 03/12** (dono: "e se eu não quiser ter nada mais de base. o keeper pode usar
  todo meu dinheiro. não tem problema."). A carteira inteira, cristal e ouro, é capital de giro.
  - Os limites que ficam, nas palavras dele: "até 12 ordens no mercado. 6 pra cada lado" (as
    ordens de câmbio, regra 8) e "pedidos de chaves de no máximo 200 chaves, contando o que já
    tem em estoque".
  - No código a base virou 0 e 0 (`MARKET_BASE_DIAMONDS`, `MARKET_BASE_GOLD`); o cristal já
    estava em 0 na stack desde 01/12 (o arco). Um valor no Env da stack volta a guardar esse
    tanto fora do giro.
  - O que muda na prática: os 30M de ouro que ficavam parados entram nas recompras, na compra
    de cristal com ouro de giro (com "Lucro em ouro" desligado) e nos pedidos de chave. O ouro
    da carteira pode ir a zero com tudo em ordens.
  - As 200 chaves viraram teto de verdade, porque o ouro deixou de ser o que segurava os
    pedidos: a chave de Pedra na bolsa com o id ainda não confirmado conta (pelo id conhecido);
    bolsa + pedidos acima de 200 (chave que chegou por fora do robô) encolhe um pedido por
    olhada; e o total é conferido de novo antes de cada pedido ou compra, com os cancelamentos
    que aconteceram de fato.
  - Cristal que chega por fora do robô (compra do dono, drop) não entra no livro: o robô só
    vende lote com custo. Fica na carteira e paga as garantias.
- **Até 03/12, base (intocável):** 100💎 + 30M de ouro. O robô nunca deixava o saldo livre
  abaixo disso.
  - O dono pode gastar jogando. Se o saldo cair abaixo da base, o robô só para de comprar e de
    pôr ordem nova.
  - **O cristal que o dono gasta sai do livro (03/12, dono: "sim, 1, 2 e 3").** O cristal gasto
    jogando continuava nos lotes: em 03/12 o livro tinha 184💎 (139 em estoque + 45 à venda) e a
    carteira 66; em 01/12 os 168💎 do arco saíram à mão. Com o livro inflado, o piso "nunca vender
    abaixo do custo" vale sobre cristal que não existe e a "metade na alta" calcula sobre o
    número errado (na prática ela não segurava nada).
    - A cada olhada limpa o robô compara o estoque do livro com o cristal livre acima da base
      (as garantias de 1💎 das ordens e dos pedidos dele contam como cristal que existe).
    - Revisão de 03/12: também conta como cristal que existe a garantia que o jogo mostra em cada
      anúncio ativo do dono em "Minhas vendas" e o cristal de uma venda de câmbio que o dono pôs à
      mão. Na captura de 29/11 a garantia vem em todo anúncio com preço em 💎 (item, sombra, lance
      de ouro) e não vem no anunciado em ouro (a venda de cristal inclusive, ao contrário do que a
      seção 2 diz). A baixa só anda para um lado, então a conta erra para o lado de não dar baixa:
      contando só as ordens do robô, cada item que o dono anunciava em 💎 saía do livro.
    - Olhada limpa: ao vivo, correio vazio ou reivindicado com o saldo já atualizado, sem
      postagem incerta e sem ordem do robô vendida, comprada ou fechada depois do correio (o
      cristal de uma compra que encheu chega por ele).
    - A falta precisa aparecer em duas olhadas limpas seguidas; sai a menor das duas, com evento.
    - Saem primeiro os lotes mais baratos (o que sobra é o mais caro: o piso de venda nunca fica
      abaixo do que o cristal restante custou). Lote que não sai inteiro encolhe em múltiplos de
      5. Cada baixa fica na tabela `writeoffs` do `market.db` (lote, 💎, custo, origem).
    - Efeito esperado: com o livro certo, a "metade na alta" volta a segurar de verdade quando a
      tendência passa de +2%/dia. A regra não mudou.
- **Capital de giro:** todo o resto. Hoje: 323 − 100 = **223💎** e 38,5 − 30 = **~8,5M de ouro**.
- **Sem teto de %.** O robô usa o giro inteiro. Cresce o capital, cresce a mão:
  - mais lotes e lotes maiores (5/10/15/50, até 6 por lado);
  - limitado só pelo `listing_limit` (50, menos os anúncios do dono) e pela garantia de 1💎 por
    ordem, que sai do giro.
- **Lucro em ouro (30/11, dono: "o script do keeper lucra em diamante, vamos lucrar em ouro agora
  pra equilibrar").** Cada volta vende o lote e recompra a mesma quantidade mais barato; a
  diferença ficava em ouro de giro e a compra nova ("comprar com ouro de giro") a transformava em
  cristal. Com a chave "Lucro em ouro" ligada no painel:
  - não abre compra nova; a compra nova aberta sai (motivo "lucro em ouro: compra de cristal novo
    sai"), e o ouro dela volta ao giro;
  - recompra, venda, escada, pivô e chaves seguem iguais: o lote fecha a volta e o lucro fica em
    ouro acima da base;
  - vaga de compra do câmbio sem ouro não tira mais o ouro dos pedidos de chave (só a recompra
    que espera tira), senão o pedido saía e voltava a cada olhada.
  - Uma mesa manual no mesmo jogo não resolvia: a carteira é uma só e o ouro acima da base virava
    compra nova do robô.
- **Lucro em cristal (02/12, dono: "eu vendo cristal caro e compro barato. O lucro fica em
  cristal").** Com a chave "Lucro em ouro" desligada, a recompra do lote vendido gasta todo o ouro
  que a venda rendeu, mais o troco da volta anterior: vendeu 10💎 a 800k, recompra 11💎 a 720k.
  - O lote volta com o tamanho que tinha. O cristal a mais vai para o lote "lucro em cristal" (custo
    médio, para cima), que vende e gira como qualquer lote quando chega a 5💎.
  - O ouro que não paga 1💎 fica de crédito no lote (`lots.credit_gold`) e entra na recompra
    seguinte; ele e o ouro da recompra que espera ficam fora da compra nova e dos pedidos de chave.
  - É a única ordem fora de 5/10/15/50 (G8): maior que o lote, na mesma classe de tamanho e paga
    com o ouro da venda (folga de 5 por 💎, do desempate de preço). Sem ouro livre para tudo, ela
    encolhe até caber, nunca abaixo do lote.
  - Por quê: até aqui a sobra só virava cristal pela compra com ouro de giro, que vinha depois das
    recompras. Na madrugada de 01-02/12 as 6 vagas de compra foram todas de recompra, a compra nova
    nunca saiu e os 13,3M de 26 voltas ficaram em ouro (e nos pedidos de chave); o cristal na
    carteira caiu de 75 para 10.
- **Custo do cristal sem histórico.** É o caso dos ~138💎 que eram base da trade 1. Esse cristal
  entra no livro pelo preço do meio do book na hora da importação: é o "custo" para medir lucro.
- **Os 85💎 dos 4 lotes cancelados** entram com o custo que já têm (659.999, 673.996, 673.001 e
  675.701).

### Lucro sem margem mínima

- **Piso de venda = custo + 1 ouro por 💎.** Lucro estrito, sem margem fixa.
- **Teto de recompra = preço médio das vendas** que liberaram aquele ouro, − 1.
- **Preço:** **topo acessível** do lado: 1 melhor que o melhor lote de até 30💎 de outro jogador,
  dentro da página 1 e sem cruzar o outro lado. A margem sai da concorrência, não de uma regra.
  - Corrigido na F1 (29/11). A versão anterior ("contra os lotes do mesmo tamanho") daria, no book
    real, compra de 10💎 a 580.001 com o topo acessível em 650.000.
- **Parede (> 30💎) não define preço nem se disputa** (regra 9). No book real, a parede de 100 do
  dreiqq a 800k puxaria o nosso lote de 50 para fora da faixa.
- **Amigos nunca são ultrapassados, no máximo empatam** (`MARKET_FRIENDS`, padrão `acais`). Vem do
  pedido de 25/11 para a ordem de 50 do acais: "dá pra cobrir… deixa igual, somos amigos".

### Pivô

Decidido pelo histórico de 21–29/11:

- o cristal subiu em média **5,45%/dia**;
- todas as quedas, de 3% a 13%, voltaram ao topo anterior **em 1 a 3 dias**.

**Pivô de venda** (cristal comprado ficou sem venda com lucro):

- **Segura.** Não vende com prejuízo e continua comprando com o ouro livre. Quem segura cristal
  num mercado em alta ganha quando ele volta.
- **Exceção:** vende com perda (≤ 5% do lote, no máximo 1 lote por dia) só com as duas condições:
  - a tendência de 3 dias está em **queda** (mediana do ask caindo > 2%/dia, 2 dias seguidos);
  - o lote está no prejuízo há > 72 h.

**Pivô de compra** (vendemos e o mercado subiu acima do teto de recompra):

- **Até 3% acima do teto:** com a tendência em alta e o preço acima do teto há ≥ 12 h, recompra
  no topo da página 1, aceitando a perda. No máximo 2 lotes por dia.
  - **Por quê:** parado em ouro, o giro perde ~1,4% a cada 6 h de alta.
- **Mais de 3% acima:** espera o recuo, porque no histórico ele veio em 1–3 dias. Enquanto isso o
  lado da venda segue ativo com o cristal que houver.

Cada pivô vira evento no painel, com a perda e o motivo. O Claude pode antecipar ou segurar um
pivô dentro desses tetos, nunca além.

### Reposicionar

- **Ajustes de 29/11 (dono: "implementar os três"), depois de medir a primeira tarde ao vivo:** o
  spread estava em 27–30% e o robô ficou 76% em ouro (vendeu 210💎 em 40 min e recomprou 40💎 em
  3 h), com as 6 recompras paradas em 5º lugar.
  - **Recompra no topo:** perdeu o 1º lugar, sobe para o topo + 1 (até 3 por olhada, porque cada
    uma é cancelar + postar e a trava deixa 6 ações; teto na venda - 1). A venda segue a regra da
    página 1.
  - **Vagas para os lotes grandes:** recompra do maior para o menor; com as 6 vagas cheias e um
    lote maior esperando, a menor compra dá a vaga (uma troca por olhada).
  - **Venda na alta:** com a tendência acima de +2%/dia, ou sem os 3 dias de série, no máximo
    metade do cristal de giro fica vendido ou à venda; as vendas novas sobem em escada (+2,5%
    cada) a partir do topo - 1, até a última linha da página 1 e dentro de ±14,9% do meio.
- **Margem na mesa (29/11, à noite, depois do print do dono "quase 40k de bandeja"):**
  - O que houve: às 18:12 apareceu um lance de 809.000, acima da venda de 750.000 de uma baleia.
    As recompras subiram para 749.999, o máximo sem cruzar o book, e mesmo assim não chegaram ao
    topo. O lance sumiu às 18:17, mas as nossas ficaram 69k acima do 2º lugar (681.013). Entre
    18:21 e 18:39 encheram 105💎 a ~749.999. Às 19:14 aconteceu de novo: o rival de 744.900 saiu
    e as 6 compras ficaram 64k acima do 2º lugar.
  - **Só se disputa rival que dá para passar.** Não define o preço quem está além do teto da
    recompra, do piso da venda ou do outro lado do book. O alvo é 1 melhor que o melhor rival
    alcançável, dentro de ±14,9% do meio (a faixa da trava). A página 1 só conta se der para
    entrar nela. O mesmo vale para a venda: com o book abaixo do custo, ela fica 1 abaixo do
    próximo acima do piso, não no piso. Às 18:11, uma venda a custo + 1 encheu com 10 de ouro de
    lucro.
  - **Volta para perto do topo:** a ordem mais de 1% melhor do que o topo pede é reposicionada
    (compra desce, venda sobe até o seu degrau da escada). Fica dentro das mesmas 3 reposições
    por olhada. Abaixo de 1%, não compensa cancelar e repostar.
  - **Sardinha briga com sardinha, tubarão com tubarão (dono, 29/11):** quem negocia 10💎 não
    fecha o lote de 37 nem o de 150. Por isso cada lote nosso só disputa preço com a sua classe:
    - sardinha: até 30💎, os nossos 5/10/15;
    - tubarão: de 31 a 99💎, o nosso 50;
    - baleia: 100💎 ou mais, nunca se cobre.

    Sem rival da classe, vale o topo das sardinhas, que era a regra para todo tamanho até aqui.
    O meio do book e a faixa da trava continuam pelas sardinhas. Às 18:12, o 50 teria ficado a
    702.704 (1 acima do do_marin, 37💎) e o 10 a 692.709, em vez de 749.999.
  - **Venda reposiciona para o seu degrau.** A mais barata do robô vai para o topo e cada uma
    acima dela para +2,5% por posição, por qualquer motivo de reposição. Antes, a venda que
    saía da página 1 voltava ao topo: às 18:41–19:08 cinco vendas se juntaram em
    749.998–750.000.
  - **Isca (dono, 29/11: "fazer a proteção contra isca"):** às 18:45 um rival pôs um lance de
    744.900 com outra venda a 745.000. As nossas compras pularam de 681.014 para 744.901. O lance
    sumiu às 19:14, e às 19:19 venderam 45💎 nas nossas compras, a 744.90x. Regra:
    - rival a menos de 1% do outro lado do book não define preço: lance colado na menor venda, ou
      venda colada no maior lance;
    - o alvo nunca passa dessa linha (compra ≤ menor venda − 1%, venda ≥ maior lance + 1%);
    - se só houver rival colado, o robô fica na linha;
    - a compra que já tinha seguido a isca desce na olhada seguinte pela regra de 1% acima, mesmo
      com a isca ainda no book.

    Os dois lados do book costumam ficar a uns 10% de distância. Por isso a linha quase nunca
    pesa fora da isca.

- **Sem vai e vem (30/11, depois da 1ª madrugada ao vivo).** Em ~14 h: 24 fills e 72
  cancelamentos, 61 deles de venda (para 10 vendas). As compras foram bem (11 cancelamentos para 14
  fills).
  - **A causa:** a escada parava na 10ª linha da página 1. Os degraus de cima eram achatados
    todos no mesmo preço, colados nela, e qualquer venda nova de rival abaixo empurrava as nossas
    para a linha 11: "saiu da página 1", cancela e reposta 3 por olhada. Quando a 10ª linha saía,
    "venda abaixo do necessário" subia todas de novo. Cada reposição voltava a olhada para 2 min.
  - **Escada com folga:** o último degrau fica na 7ª linha (3 de folga). Só uma venda fica achatada
    no teto; venda nova sem degrau próprio espera ("escada cheia").
  - **Ordem nova não se mexe:** venda com menos de 30 min, compra com menos de 10 min (vencer em
    30 min vale sempre). A venda só sobe para o seu degrau com mais de 3% de diferença e 1 h de
    book (era 1%, sem idade).
  - **Guerra de +1:** o mesmo lado e tamanho reposicionado 3 vezes na última hora para de correr
    atrás do topo e da página 1 até a hora esfriar. Renovar antes de vencer e descer a compra que
    ficou cara (isca) continuam valendo.
  - **Teto por hora na trava (G7):** 40 ações e 12 cancelamentos (o plano já previa as 40; o código
    só tinha as 6 por ciclo). A renovação antes de vencer passa do teto de cancelamentos. A
    contagem sai do livro (postadas e fechadas na última hora), então sobrevive a deploy e
    reinício.
  - **Cadência:** ordem nova (repor, recomprar, vender lote) e carta no correio voltam a olhada para
    2 min; reposicionar não. Corrigido junto: a venda que chegava pelo push entre uma olhada e
    outra não segurava os 2 min (o ciclo zerava o sinal antes de olhar).
- **Cristal girando (30/11, dono: "não tem como a gente ficar segurando o cristal pra sempre. Uma
  hora a gente vai ter que aceitar o loss pra máquina continuar girando").** Às 15h o robô tinha
  15💎 à venda de 293: com a escada de 2,5% só cabiam 1 ou 2 vendas até a 7ª linha, e o lote mais
  barato ia primeiro, então os de 745-750k (118💎) nunca ganhavam vaga, mesmo com o topo a 784k.
  - Escada de 1%: cabem 3 ou 4 vendas até a 7ª linha. No ar às 15:46, não bastou: com as 7
    primeiras linhas a menos de 1% do topo, seguiu "escada cheia" com 15💎 à venda.
  - Uma escada por tamanho (15:59, dono: "sim, faz e sobe"): o 1º de cada tamanho no topo da
    classe dele, o 2º do mesmo tamanho +1%. Até 4 vendas no topo em vez de 1 ou 2. Risco aceito:
    uma varredura de sardinhas leva as nossas de 5, 10 e 15 juntas no preço do topo.
  - Vende primeiro o lote mais caro com lucro no preço do degrau; sem nenhum com lucro, o que pode
    pivotar (até 5% de prejuízo, 72 h travado com o mercado caindo); sem ele, o mais barato.
  - Todo lote parado acima do mercado marca o relógio do pivô (antes só o escolhido marcava, e o
    lote caro nunca chegava ao pivô).
- **Compra em dois níveis (03/12, dono: "sim, 1, 2 e 3").** Toda compra do robô ia para o topo + 1;
  a venda tinha escada, a compra não.
  - O que houve: as 4 recompras estavam a 775.001/775.002 para cobrir um rival sozinho (kazumitsu,
    775.000). O nível seguinte era 760k, com ~85💎 de lances. Às 10:05 o hexatombe despejou 41💎
    nas quatro de uma vez: até ~0,4M pagos a mais. E cada +1 de um rival movia todas: nas últimas
    93 ordens fechadas, 38 cancelamentos para 20 compras (a venda: 4 para 26). As vendas saíram
    todas entre 812k e 817k; as compras, de 725k a 775k.
  - **Nível** = lances de rivais a até 0,5% do melhor da classe. **Topo fino** = nível com até 30💎.
  - Com o topo fino e um nível abaixo, só **uma** compra do robô cobre o topo (a mais cara das
    abertas; sem nenhuma, a próxima que entrar). As outras ficam 1 acima do nível de baixo, no
    máximo 2,5% abaixo do topo (book ralo não vira lance morto) e na página 1 quando dá.
  - Topo com mais de 30💎 de rivais é nível de verdade: todas vão nele, como antes.
  - As de baixo só se mexem com mais de 0,3% de distância do alvo, para cima ou para baixo: a
    guerra de +1 fica só com a que cobre o topo (que segue com o teto de 3 reposições por hora).
  - Isca e teto da recompra seguem valendo por cima; o painel mostra "compra em dois níveis"
    quando a regra está agindo.
- **Salto na compra (08/12, dono: "mais uma ordem completamente fora. Bem acima dos outros").**
  - O que houve: às 09:30 o paradox69 pôs 10💎 a 800.000, 12,6% acima de todo o resto (710.201,
    com 170💎). A recompra do lote 117 era a única compra da classe, então era a que cobre o topo,
    e foi a 800.001. Ele baixou o dele para 720.000, e às 09:39 venderam 11💎 na nossa: ~0,99M
    pagos a mais (89.799 por 💎). O cérebro viu às 09:34 e achou que não era isca, porque a isca só
    olhava a distância até a venda (1%). Em 06/12 foi igual, com um lance de 891.177 e o seguinte a
    836.015.
  - Regra: lance de verdade tem companhia. O topo da compra só define preço com **mais de 30💎** de
    rivais (de qualquer tamanho, ele incluído) entre ele e **2,5% abaixo**. Sem isso ele sai da
    conta e o lance seguinte é testado do mesmo jeito (dois lances soltos de 10💎 também não
    puxam). Vale para todas as compras, a que cobre o topo inclusive.
  - O meio do book (a referência da faixa da trava, ±15%) também ignora o lance solto. Sem isso
    a trava barrava a compra no nível de verdade: com o paradox69 o meio subia de ~805k para ~850k.
    Efeito ao lado: o caso de 29/11 (lance de 809.000 acima da venda de uma baleia) deixa de
    prender a compra de 10💎 no piso da faixa (692.709) e ela fica 1 acima do rival dela (681.014).
  - Book ralo (nenhum lance com companhia): vale o topo de sempre, e as regras de dois níveis
    seguem como estavam.
  - A compra que já subiu atrás do lance solto desce na olhada seguinte pela volta ao topo
    (0,3%), depois dos 10 min da ordem nova. O plano anota "salto: lance solto a X não define o
    preço da compra; conta a partir de Y".
  - Custo aceito: quando um comprador sozinho sobe o mercado de verdade, o robô fica em segundo
    até outros lances chegarem perto dele.
- **Estudo do mercado (08/12, dono: "cria uma estrutura pra gente conseguir estudar o mercado ...
  começar a encher ordem de player sempre que valer a pena, ao invés de só criar ordem ...
  'Dominância de mercado'").** Uma semana só de coleta; a decisão vem depois, com os números.
  - **Hipótese:** ordem solta é oportunidade, não só risco. Quando alguém põe um lance bem acima do
    resto, em vez de cobrir a gente vende nele (enche a ordem pelo "Trocar"). Em 08/12 seriam
    10💎 a 800.000 com a recompra a ~710k: ~0,9M na hora. Quando alguém põe uma venda bem abaixo,
    a gente compra nela e revende no nível. No câmbio não há taxa, e quem toma leva a ordem
    inteira.
  - **O que é coletado** (`app/market/study.py`, arquivo `slots/<n>/study.db`, fora do
    `market.db`, retenção de 60 dias). Nada disso clica além da aba Histórico.
    - `book_reads`: cada olhada (2 a 15 min com o mercado ligado). Guarda os topos e o nível de
      verdade dos dois lados (a regra do salto, espelhada na venda), os 💎 em cada lado e as
      ordens novas e sumidas.
    - `book_orders`: cada ordem vista, com jogador, tamanho, preço, 1ª e última vez vista, o nível
      do lado dela e o topo do outro lado quando apareceu, e quando sumiu antes de vencer.
    - `tape`: a aba Histórico (últimas 100 vendas do mercado inteiro), lida a cada 10 min (~3 s a
      mais na olhada). O jogo manda vendedor e comprador vazios (1ª leitura ao vivo, 08/12 11:25:
      100 de 100 sem nome), mas o `listing_id` é o id da ordem do book: ordem sumida com venda
      aqui foi enchida; sem venda, foi cancelada ou trocada. Quem encheu a dos outros não se sabe.
      As 100 vendas cobriram 1 h do mercado inteiro (13:24 a 14:24 UTC).
    - `tape_reads`: cada leitura do histórico, com `gap` quando 100 vendas não cobriram o
      intervalo (aí a leitura fica mais frequente).
    - `our_fills` (08/12, depois da 1ª leitura): as nossas ordens de câmbio vendidas, com o
      comprador, tiradas de "Minhas vendas" (o anúncio vendido da própria conta traz o nome; a
      captura do laboratório tem 35 assim). É a fonte da isca.
  - **Relatório** (`python -m app.market.study_report --db /data/slots/1/study.db --days 7`, só
    leitura):
    - cobertura por hora;
    - perfil por hora do dia (níveis, spread, profundidade, negócios por dia);
    - ordens soltas (mais de 2,5% fora do nível do lado delas): duração, fim (enchida, trocada
      por outra do mesmo jogador, cancelada, vencida) e quanto daria tomar cada uma contra o
      nível;
    - quem solta ordens assim;
    - a nossa fatia do câmbio: 💎 das nossas ordens enchidas contra os 💎 do Histórico;
    - quem enche as nossas (`our_fills`), com "isca provável" quando quem encheu tinha uma ordem
      solta do mesmo lado na hora anterior.
  - **Buracos conhecidos:**
    - sem olhada não há dado: mercado desligado, keeper desligado, pausa das masmorras;
    - a ordem que nasce e some entre duas olhadas não aparece;
    - a convenção dos campos de uma venda de câmbio no histórico segue a do anúncio (vista ao
      vivo em 08/12: em ouro, `quantity` = 💎 e `total` = ouro; em 💎, `quantity` = ouro e
      `total` = 💎; `unit_price` = `total`, não o preço por 💎);
    - quem encheu a ordem dos outros (o Histórico não diz).
  - **Para decidir em ~15/12:** quantas ordens soltas por dia e de que tamanho; quanto duram (dá
    para tomar na mesma olhada?); quanto renderiam; se somem enchidas por outros (concorrência)
    ou trocadas (isca); quem são os repetentes; e o risco de tomar: vender cristal num lance
    alto deixa o lote para recomprar no nível, e se o nível cair junto o ganho some.
- **Volta ao topo de 0,3% na compra (03/12, dono: "ok, pode apertar pra 0,3").** Às 11:15 a compra
  estava a 765.001 com o lance seguinte a 761.000 (0,5% acima do necessário) e, com a folga de 1%,
  ficava. A venda continua com 1%. Se o cérebro mexer em `volta_topo`, o valor dele vale para os
  dois lados.
- **Carteira a cada olhada (30/11, dono: "o robô está lucrando de fato?").** O livro guarda, a cada
  olhada, ouro e cristal livres, o ouro das compras de câmbio, o cristal das vendas, o ouro ainda
  retido nos pedidos de chave, e as Pedras e chaves (tabela `wallet`, 90 dias).
  - Revisão (30/11): o pedido de chave conta só o ouro do que falta chegar (contava o pedido
    inteiro até fechar: as chaves entregues valiam duas vezes e depois sumiam de uma vez). Entram
    as chaves da bolsa e as Pedras dos anúncios do robô; sem elas o patrimônio caía a cada entrega
    e a cada anúncio, e subia quando vendia. "Meus pedidos" segue o pedido criado e cada entrega
    entre uma leitura e outra (a leitura é a cada 30 min).
  - Patrimônio a preço do momento: ouro + compras + pedidos + (cristal + vendas) × meio do book +
    (Pedras na bolsa + à venda) × cotação da Pedra + chaves × custo do pedido. Pontos gravados
    antes da revisão não têm chaves nem Pedras à venda.
- **Ouro da recompra primeiro (30/11).** A compra de 5💎 com sobra de ouro segurava o ouro de que
  um lote vendido precisava para a recompra, e o ciclo dele não fechava.
  - Recompra esperando (sem ouro ou sem vaga) tira a menor compra de ouro novo que, somada ao ouro
    livre, paga a recompra (cancela e posta a recompra no lugar; uma troca por olhada). Recompra de
    lote vendido nunca sai para isso.
  - Compra nova com ouro de giro só usa o que sobra depois do teto das recompras que ainda esperam.
- **Câmbio:** saiu da página 1 do book (10 linhas por lado, entre os lotes do mesmo lado), pode
  reposicionar no ciclo seguinte (com a idade mínima acima). Os limites são o piso e o teto acima e a cadência da regra 15.
- **Pedidos de compra de chave:** o preço segue a pedra.
  - O teto é recalculado a cada ciclo de materiais com o preço atual da pedra.
  - O pedido acima do teto novo é reposicionado para baixo.
  - O pedido que saiu do topo entre os pedidos da mesma chave sobe até o teto, nunca além.

### Chaves na vitrine

- **Pode comprar** anúncio de outro jogador das 4 chaves de pedra se:
  - o preço por chave estiver ≤ teto (pelo piso de 1 pedra/chave com a pedra a preço de agora,
    sem margem extra além do lucro);
  - o estoque daquela chave estiver abaixo de 100.
- É a única compra de ordem alheia que o código tem. Cada compra vira evento.
- **Confirmação (01/12 10:40, ao vivo).** Depois do COMPRAR, o jogo troca o conteúdo do mesmo
  modal por uma confirmação, com "Voltar". O script antigo procurava a confirmação em outro modal,
  não achou, e a janela ficou aberta parando o mercado (o cérebro viu a janela e, certo, não
  confirmou nem achou botão de fechar). Agora:
  - confirma só se o passo cita o item e o total (por extenso, "3.200.000", ou abreviado,
    "3,2M"); o cabeçalho do anúncio continua no modal com a quantidade do anúncio, então
    quantidade e preço sozinhos não bastam;
  - rótulo de confirmação desconhecido ou conta diferente: "Voltar" e "Fechar", e o evento traz
    os botões e o texto do passo;
  - nunca deixa a janela aberta (Voltar, Fechar, e o Esc por último).

## 5. Regras → implementação

| # | Regra | Onde | Como |
|---|---|---|---|
| 1 | Cristal é o ativo base; o estoque base não diminui | guard | sem base desde 03/12 (seção 4b; era 100💎 + 30M de ouro): nenhuma ação gasta mais do que há na carteira |
| 2 | Lucro em ouro e em cristal separados; vender não recomprado não é lucro | ledger | lote = ciclo compra→venda; lucro só em ciclo fechado; relatório separa as duas moedas |
| 3 | Vender só cristal comprado mais barato; se não entrou, não vende | engine + guard | ask só para lote do giro com custo conhecido (cristal sem histórico entra pelo meio do book na importação); preço ≥ custo + 1 |
| 4 | Recompra ≤ preço médio de venda; pivô → aceita perda | engine + brain + guard | teto = média das vendas que liberaram o ouro − 1; pivô pelas regras da seção 4b |
| — | Preço mínimo de venda = custo + 1 (mesma exceção) | guard | sem margem mínima (dono, 29/11): lucro estrito |
| 5 | Estoque base | ledger | nenhum desde 03/12 (seção 4b; era 100💎 + 30M de ouro) |
| 6 | Capital em ordens | guard | a carteira inteira; sem teto de %; cresce com o capital; limite de 6 ordens por lado |
| 7 | Nunca zerar ouro nem cristal | guard | caiu em 03/12 (dono: "o keeper pode usar todo meu dinheiro") |
| 8 | Lotes 5/10/15/50, até 6 por lado, diversificado | engine + brain | tamanhos permitidos no guard; mistura proposta pelo brain, padrão do motor sem ele; teto também pelo `order_limit` do jogo |
| 9 | Não disputar parede > 30; pegar fill do pequeno e do grande | engine | compete só com lote do mesmo tamanho; lote de 50 empata com parede, nunca passa (precedente do acais em 25/11) |
| 10 | Reposicionar quando sair da página 1 | engine | fora da página 1 → reposiciona no ciclo seguinte, dentro do piso e do teto; o piso vale mais que a página 1 (decisão da trade 1 em 27/11); pedidos de chave seguem o preço da pedra (seção 4b) |
| — | Ordem de câmbio vence em 24 h (laboratório) | engine | renova a ordem do robô antes de vencer, no preço do momento e com as mesmas travas; vencida, trata a devolução |
| 11 | Pedidos: chaves 100 de cada, pedra 30; repor só quando vender/usar | engine | estoque pelo `InventoryDelta`; repõe a diferença usada |
| 12 | Vender 100% na vitrine | engine | toda pedra que entra é anunciada (nunca equipamento: `def_id` em lista fechada, `locked`/`equipped_slot` fora) |
| 13 | Preço atual antes de vender ou repor | engine | lê a vitrine na hora; `MarketPriceHintResult` como referência |
| 14 | Vitrine cobra 10% | engine | piso de venda = custo ÷ 0,9 + 1 |
| 14.5 | Coletar devolvidos e reanunciar | engine | `MailArrived` tipo devolução → coleta → reanuncia no preço do momento |
| 14.6/14.7 | Chave é para farmar pedra; comprar só se valer (3 pedras a cada 3 chaves) | engine + brain | teto pelo piso (seção 2); pesca abaixo do teto (seção 6) |
| 15 | Cadência 2–15 min, volta a 2 com ordem | runner | seção 4; o correio vem pelo push, sem olhar badge; reposicionar não volta a 2 min (30/11) |
| 16 | Sem cara de bot, respeitar cadência | runner | limites de ação por ciclo e por hora; sem disfarce (seção 1) |
| 17 | Não mexer em equipamento, anúncios do dono nem Recompensa | guard + ui | só cancela id que o robô criou; a interface não tem ação de equipamento; reivindicação seletiva |
| 18 | Registrar cada fill e o saldo dos lotes | ledger | fill por `MarketSold`/`MarketOrderUpdate` + ENCERRADOS na reconciliação |
| 19 | Correio sempre "Reivindicar tudo" | runner | exceto com Recompensa pendente (17 vale mais) |

### Trava dura (guard)

Testada com casos de borda, nunca desligável pelo brain:

- **G1** Venda ≥ custo + 1. Única exceção: pivô de venda pela seção 4b (perda ≤ 5%, 1 lote/dia).
- **G2** Recompra ≤ teto. Única exceção: pivô de compra pela seção 4b (≤ 3% acima, 2 lotes/dia).
- **G3** Nenhuma ação gasta mais do que o saldo livre, garantias incluídas. Sem base desde
  03/12, o saldo livre é a carteira inteira (antes: o que passava de 100💎 + 30M de ouro).
- **G4** Chave só até o teto (o empate pela Pedra de agora, até 100.000). Bolsa + pedidos do robô ≤
  400 chaves, as 4 somadas (seção 4b).
- **G5** Cancelar só `listing_id`/`order_id` que o robô criou (gravado no livro na hora do
  `MarketCreated`). Tudo o mais em "Minhas vendas" é do dono.
- **G6** A única compra de ordem alheia que o código tem é anúncio de vitrine das 4 chaves de
  pedra, com G4. Não existe código para tomar ordem de câmbio, item ou pedido de outro jogador.
- **G7** Até 6 ações por ciclo, 40 por hora e 12 cancelamentos por hora (30/11; a renovação antes
  de vencer passa do teto de cancelamentos). Mais que isso espera a hora seguinte.
- **G8** Tamanho no conjunto permitido. Câmbio ≤ 6 ordens por lado. Anúncios ≤ `listing_limit`
  menos os do dono. Pedidos de compra ≤ `order_limit`.
- **G9** Preço dentro de ±15% do meio do book. Total = quantidade × unitário. A cotação da tela
  confere antes de confirmar.
- **G10** Estado desconhecido → nenhuma ação, só evento. Inclui:
  - snapshot fora do esquema;
  - modal desconhecido;
  - AFK;
  - janela do usuário;
  - tela remota;
  - fase ≠ jogando;
  - livro que não bate com o jogo.

### Reconciliação e idempotência

- Toda ação espera a resposta no feed (`MarketCreated`/`MarketCanceled`/pedido criado) por até
  20 s.
- Sem resposta = resultado desconhecido: lê "Minhas vendas" (`MarketMyListings`) antes da próxima
  ação. Nunca reposta às cegas.
- No começo de cada ciclo, o livro é comparado com as ordens abertas do jogo:
  - ordem do robô que sumiu sem fill vira evento;
  - ordem que o robô não conhece é do dono.

## 6. Pescar chaves

Pedido de 29/11.

- **Para cada chave da lista** (Ogro Tirano, Matriarca Tumular, Minotauro do Labirinto, Colosso
  Glacial; seção 2b): teto pelo piso garantido (seção 2), recalculado a cada hora com o preço da
  pedra de agora. Hoje, com a pedra a 250k, o teto fica em ~205k.
- **Concorrência:** há pedidos alheios de Ogro a 170–175k e de Minotauro a 225k. A escada não
  passa do teto para ganhar fila.
- **Escada de pesca:** pedidos de compra em 2–3 degraus abaixo do teto, por exemplo 70%, 80% e
  90%, somando até 100 por chave (regra 11). O degrau mais alto só existe se houver margem.
  Pedidos expiram em 2 dias e o robô renova. Faltou capital de giro, corta primeiro o degrau mais
  alto.
- **O preço segue a pedra** (seção 4b, "Reposicionar"): a pedra caiu e a escada desce; a pedra
  subiu e a escada pode subir até o teto novo.
- **Repor só o que foi usado ou vendido** (regra 11, via `InventoryDelta`).
- **Anúncio barato na vitrine** das 4 chaves:
  - compra se o preço estiver ≤ teto e o estoque < 100 (seção 4b);
  - olha a vitrine a cada ciclo de materiais;
  - cada compra vira evento.
- **A pedra que cair** das masmorras que o dono roda entra pelo `InventoryDelta` e vai à venda
  (regra 12).

## 7. Claude pela API

- **Modelo e chamada:**
  - `claude-opus-5-5` pelo SDK oficial `anthropic`;
  - `thinking` adaptativo (no Opus 5.5 não desliga; o esforço é o único controle);
  - `output_config.effort`: `xhigh` (o "extra effort" do dono; a escada da doc é low, medium,
    high, xhigh, max), com `max_tokens` folgado (32k) para o pensamento caber;
  - saída por `output_config.format` com esquema JSON → pydantic → guard;
  - `fallbacks: "default"` (beta `server-side-fallback-2026-07-01`);
  - sem `temperature` (dá 400 no 5.x).
- **Cache:** quase não pesa aqui. As chamadas ficam horas uma da outra, então o cache de 5 min
  raramente é lido, e o de 1 h custa 2× para gravar. A entrada é pequena (~6k tokens, ~US$ 0,02),
  e o que pesa é a saída com o pensamento. Fica só o `cache_control` de 5 min no prompt de sistema,
  que paga quando as chamadas vêm em sequência (pergunta do dono seguida de outra).
- **Falha:**
  - timeout de 120 s, 2 tentativas do SDK;
  - a chamada roda fora do laço do mercado e nunca o segura;
  - sem resposta, vale o último plano;
  - recusa ou `max_tokens` = nada muda.
- **Custo** (preços de 29/11: US$ 4 entrada, US$ 20 saída, US$ 0,20 cache lido, por milhão de
  tokens; o pensamento é cobrado como saída):
  - **Por chamada em `xhigh`:** ~6k de entrada (US$ 0,02) e 4,5–9,5k de saída com o pensamento
    (US$ 0,09–0,19), ou seja, **~US$ 0,11–0,21**. É estimativa: as primeiras chamadas medem, e o
    teto vale pelo custo real.
  - **Por que a extensão "não gastava":** o plano do claude.ai é preço fixo com limite de uso; a
    API cobra cada token. O mesmo laço de 2 em 2 min pela API seria ~720 chamadas/dia, ou seja,
    US$ 80–150/dia. Por isso o Claude em todo ciclo foi descartado.
  - **Este plano: só por gatilho, ~US$ 70/mês.**
    - Revisão diária: ~US$ 0,25.
    - Até 12 chamadas de gatilho por dia: ≤ US$ 1,80.
    - Perguntas do dono: o resto do teto do dia.
    - Total: ≤ US$ 2,30/dia, ≤ US$ 70/mês.
  - **Se a média passar de US$ 0,20 por chamada:** os gatilhos descem para `high`, e o `xhigh`
    fica para a revisão diária e o pivô. O Sonnet 5.5 corta o custo pela metade; a escolha de
    modelo é do dono.
  - **A decisão de cada olhada fica no motor:** "vale cobrir esta ordem?", classes de tamanho,
    isca e escada (seção 4b). Precisa ser instantânea, sem custo e testável.

- **Gatilhos** (cada um com espera própria). Os que caem a menos de 20 min um do outro viram uma
  chamada só, e o máximo é de 12 por dia. Números de 29/11, nas 8 h ao vivo (12:55–20:56), com 139
  olhadas e 79 com ação, todas resolvidas pelo script:

  | Gatilho | Espera | 29/11 |
  |---|---|---|
  | Topo acessível (venda ou compra) andou mais de 5% em 1 h | 2 h | 5 |
  | 3 ou mais fills nossos em 10 min (despejo ou varredura) | 1 h | 4 |
  | Isca no book (lance a menos de 1% da venda) | 2 h | 1 |
  | Lote travado: compra há 6 h, venda há 24 h (revisão de 01/12; antes 12 h e 72 h) | 12 h por lote | 1 |
  | Giro parado: nenhuma ordem do robô encheu em 6 h, com o robô olhando o tempo todo (01/12) | 6 h | — |
  | Revisão diária às 09:00 BRT (e, no F3/F4, pedras e chaves) | 24 h | — |
  | Pergunta do dono no painel | — | — |

  O giro parado é o gatilho do objetivo principal (dono, 01/12: "a ideia do cérebro é
  principalmente manter o lucro girando"). Conta só com o robô olhando: um preço gravado por
  olhada, sem buraco maior que 30 min nas 6 h (masmorra, keeper fora e reconexão não disparam).

  Juntando os que caíram perto, foram ~8 chamadas em 8 h. Era o 1º dia, com o robô ainda se
  ajeitando no book. Num dia assim, o teto de 12 corta o resto.

  A revisão diária espera a 1ª leitura da vitrine de Pedra e chaves feita depois das 09:00. Se a
  leitura não vier, ela vai sem ela 2 h depois de vencer, e nesse meio tempo não segura os outros
  gatilhos. Motivo: em 01/12, a 1ª chamada real foi a revisão, logo depois do restart e antes
  dessa leitura, e saiu "Sem dado de Pedra/chaves no estado".
- **Registro:** cada chamada vai ao livro com:
  - modelo;
  - tokens (entrada, saída, cache lido, cache gravado);
  - latência;
  - custo estimado;
  - `request_id`;
  - `stop_reason`.

  O prompt não leva segredo: só o estado do mercado e os apelidos públicos do book.

### O que o Claude decide

A resposta é um JSON validado por esquema. Cada ajuste vem com validade de 1 a 24 h; venceu, o
motor volta ao padrão. Tudo é cortado nas faixas abaixo, e a trava confere de novo:

1. **Botões do motor:**
   - metade segurada na alta (`HOLD_SHARE` de 0,3 a 0,8);
   - degrau da escada (1% a 5%);
   - linha da isca (0,5% a 3%);
   - volta para perto do topo (0,5% a 3%).
2. **Pausa de um lado:** compra ou venda, por até 12 h (despejo, queda forte). Revisão de 01/12:
   no máximo 12 h somadas por lado em 24 h. Renovar a cada chamada segurava as recompras (ou as
   vendas) sem fim, contra o giro; o que passa disso é cortado ou descartado.
3. **Teto de compra nova:** por algumas horas, dentro da faixa de ±15% da trava.
4. **Pivô:** para o lote travado, aceita ou não e com que perda, dentro dos tetos da seção 4b (venda
   ≤ 5%, recompra ≤ 3%). O cérebro dispensa a tendência e as 72 h/12 h da regra fixa, mas o motor
   só pivota lote travado há 24 h (venda) ou 6 h (recompra) (revisão de 01/12: o lote fica marcado
   assim que o mercado passa do custo, e um que caiu há minutos não vende com perda). O pedido
   vale 12 h e é cortado se o lote não chega lá nesse prazo; negar o pivô vale sempre. O gatilho
   de lote travado usa as mesmas horas.
5. **Chaves (F3/F4):** teto e escada pela média e mediana de 30 dias, na revisão diária.
6. **Nota no painel:** por que mudou, em até 500 caracteres; responde também as perguntas do dono.

O Claude nunca clica, nunca vê credencial e nunca posta ordem: só mexe nesses botões.

7. **Janela desconhecida** (dono, 01/12, depois da noite parada pelo "De volta do Coliseu"):
   - o Claude escolhe o botão que fecha a janela (ou nenhum);
   - o código só aceita botão das ações do modal com rótulo de fechar, de uma lista fechada
     (`app/market/modals.py`, `CLOSE_LABELS`);
   - a regra (classe ou título + rótulo) fica no livro, e da 2ª vez a janela fecha sem chamar o
     Claude. Quem clica continua sendo o robô, pela regra.
   - Revisão de 01/12: a regra pela classe guarda também o título, quando o modal tem um. A
     classe pode ser comum a vários avisos, e o "ok" aprendido num não confirma o outro (a outra
     janela da mesma classe vai ao Claude como desconhecida).
   - **Esc antes do Claude (02/12).** Dono: "pra fechar uma janela que o robô não quer usar, é só
     clicar nela e apertar esc. ter janela nova não deveria ser um problema". Testado ao vivo em
     02/12, com eventos sintéticos como os do robô:
     - o pointerdown no título dá o foco à janela (`.slWinFocused`); mousedown e click não dão;
     - o keydown Escape (no document ou no window) fecha a janela em foco;
     - com modal aberto (ficha "Estatísticas complementares", formulário "Novo pedido de
       compra"), o Esc fecha o modal de cima e deixa a janela de baixo;
     - sem nada em foco, o Esc abre o "MENU DO CAÇADOR" (`.slGm`), e o segundo Esc fecha.
     O preparo do mercado e o das masmorras fecham assim, de cima para baixo, todo modal sem regra
     (menos o aviso de AFK, os benignos e o "Sair da caçada" do próprio fluxo) e, no mercado, toda
     janela que o robô não usa. O que o Esc não fechar segue para o Claude, como antes. Com alguém
     na tela remota nada disso acontece: a janela pode ser do dono, e o robô espera como antes. O
     fechar do Mercado e do Correio na luta usa o mesmo clique e Esc depois do ✕.

## 8. Dados

- **`market.db` por slot**, no volume `leveling_data`:
  - `lots`: tamanho, estado comprando/estoque/vendendo, custo, última venda;
  - `orders`: id do jogo, lado, quantidade, preço, quem criou (robô/importado/dono), lote,
    criada/fechada;
  - `fills`: só por append;
  - `decisions`: origem, plano, recusas do guard;
  - `llm_calls`.
- **Importação do estado herdado (seção 2):** não há ordem de câmbio aberta. Os 85💎 dos 4 lotes
  cancelados entram no giro com o custo que já têm (P10). O resto do giro entra pelo meio do book
  na hora da importação. A base é 100💎 + 30M de ouro (P1).
- **Backup:** o volume do keeper está **fora** do B2 de propósito ("um login novo recupera
  tudo"). O livro não se recupera: sem ele some o custo dos lotes, e o robô venderia sem piso.
  Proposta: exportar o `market.db` (cópia consistente com `.backup`) para o B2 pelo
  `muhbianco-backup` (03:45 UTC).

## 9. Fases

Cada fase só começa com a anterior aceita.

### F0 — Laboratório ao vivo

**Situação em 29/11:**

- **Feitos** (seção 2b): L1, L2, L3, L4, L5 e L6 (nesta, só os arquivos de locale carregados).
- **Pendentes:** L7 e L8, com ok explícito. Podem ficar para o começo do F2, na sombra.

**Plano original:**

- **Precisa:** ~1 h com a conta do dono fora do PC.
- **Onde:** container descartável da imagem, cópia do perfil do slot 1 e segredo montado só
  leitura (mesmo método das sondas de 12/11). Com o token apagado (o dono assumiu), a primeira
  abertura entra com senha.
- **Só leitura:**
  - **L1** formato dos quadros: `ServerMessage` cru? compressão? Decodificar 210/211/200/201/60/9
    ao abrir mercado, book, minhas vendas, correio e mochila.
  - **L2** `MarketConfig` real: `order_limit`, `listing_limit`, `diamond_deposit`, `sale_fee`,
    `exchange_*`, `durations_hours`.
  - **L3** tamanho da página do book na tela e relação com o book inteiro do protocolo.
  - **L4** tempos de cada passo da interface com a CPU do slot no teto (2,5 núcleos, WebGL em
    software). Daí saem os timeouts.
  - **L5** tela de drops das chaves (Ogro, Matriarca, Colosso, a 4ª): chance, pity e conteúdo do
    pacote. Preço atual da pedra e das chaves, com `MarketPriceHintResult`.
  - **L6** textos do locale do mercado e do correio para casar sem texto fixo, como o keeper já
    faz com os bloqueios.
- **Com ok explícito, uma ação por vez:**
  - **L7** postar e cancelar 1 bid de 5💎 bem abaixo do book (sem chance de fill): ver
    `MarketCreated`, garantia e `MarketCanceled`.
  - **L8** criar e cancelar 1 pedido de compra de chave a preço baixo.
- **Saída:**
  - quadros de exemplo, sem segredo, como fixtures de teste;
  - tabela de tempos;
  - `MarketConfig`;
  - drops.

### F1 — Leitura e sombra

- **Escopo:** feed + ledger + reconciliação + card do painel só-leitura + importação do estado.
  `MARKET_MODE=shadow`: o motor calcula, o guard filtra e tudo vai para eventos, sem clique.
- **Aceite:** 24–48 h sem divergência entre o livro e o jogo. As decisões em sombra fazem sentido
  para o dono.
- **Situação em 29/11:** em produção na sombra desde `1e52a82e8114` (29/11). O dono dispensou as
  24–48 h de sombra: "vamos ligar a flag e já começar fazer as coisas", assistindo pela tela
  remota.

### F2 — Câmbio ao vivo

- **Escopo:** interface (post/cancel/collect) + motor + guard.
- **Rampa de validação:** dispensada pelo dono em 29/11. O ciclo já vai com o plano inteiro (até
  6 ações por ciclo, 6 ordens por lado); o dono assiste pela tela remota no começo.
- **Aceite:**
  - 48 h sem ação recusada pelo jogo;
  - nenhuma ordem do dono tocada;
  - lucro por ciclo ≥ margem.
- **Situação em 29/11:** código pronto e no deploy das chaves (abaixo), com `MARKET_MODE=live`.
  - **Post:** o livro só registra com a ordem criada que o jogo devolve (id, criação, vencimento).
    Venda de parte de um lote separa um lote novo com o mesmo custo. Compra com ouro novo abre um
    lote "compra"; recompra prende a ordem ao lote que vendeu.
  - **Cancelamento:** só ordem do livro, com o cancelado confirmado pelo jogo.
  - **Reconciliação:** a cada ciclo, "Minhas vendas" contra o livro. Vendida → ciclo fechado com
    lucro; cancelada/vencida → o lote volta (compra de ouro novo some).
  - **Ordem e anúncio que o jogo não mostra mais (25/12):** "Minhas vendas" traz os ativos e as
    encerradas de CRIAÇÃO mais nova (na captura, 100 linhas: 4 ativos e 96 encerradas), não as que
    acabaram por último. O robô cria umas 150 ordens por dia: a que durou muito já acaba fora da lista, e o livro só fechava o que
    via nela. Foi assim com a venda 683039 (50💎) e com 14 anúncios de Pedra, que duram 48 h: 7
    venceram assim, e 7 saíram da vitrine com o mercado sem olhar (06/12 e 09/12).
    - Fecha em duas olhadas sem aparecer em nenhuma lista, e só com prova: as listas inteiras (o
      total de ativos do jogo bate; no câmbio, também o book sem corte) ou o vencimento há mais de
      10 min. Antes, lê o Histórico de novo (espera até 30 min por ele): vendida conta como vendida,
      senão a recompra que encheu seria comprada outra vez.
    - Anúncio de Pedra fecha com a hora em que venceu (ou a da olhada, se saiu antes), para as
      pedras não contarem de novo como a caminho. Aberto no livro depois de contado pela guarda, ele a fazia parar de gravar: ela
      seguia de um retrato velho e segurava mais que os 30%.
    - Venda de Pedra cujo aviso se perdeu (135 pedras de 7 dos 89 anúncios vendidos até 25/12) entra
      no livro ao fechar o anúncio, pela própria lista ou pelo Histórico, só a que o livro não tem.
      Antes a guarda lia a venda como pedra que não entrou, e pedra dela ia à venda. Segue sem
      registro a que nem a lista nem o Histórico mostram.
    - A mesma recusa de cancelamento da mesma ordem avisa a cada 2 h; a que para as ações da olhada
      avisa sempre.
  - **Ordem em partes (28/12):** o cliente novo do jogo deixa levar só uma parte da ordem de câmbio,
    de 1💎 para cima. O resto segue anunciado pelo mesmo preço, e a parte é paga na hora, pelo
    correio. Formatos em `lab/market-mail-proto.txt`:
    - `MarketListing.quantity` e `total` são o que resta; `sold_quantity`, `sold_total` e
      `sold_net`, o que já saiu. No vendido até o fim, o próprio cliente mostra só o que saiu.
    - `MarketSold.remaining` é o que ainda está na ordem, na unidade de `quantity` (💎 na venda,
      ouro na compra); 0 = acabou.
    - Conta do cliente: na venda, quem leva `n`💎 paga `n × total ÷ quantity` arredondado para cima;
      na compra, recebe arredondado para baixo. As ordens do robô têm preço inteiro por 💎, então a
      parte e o resto dão conta exata.
    - **Livro:** cada parte é um fill com o que restava depois dela. A ordem e o lote seguem presos
      até ela acabar. As partes somam a ordem: fecha como antes. Cancelada ou vencida: o lote se
      divide, a parte fecha como vendida (espera a recompra) ou comprada (volta ao estoque com o
      custo dela) e só o resto volta.
    - **Aviso repetido** não conta: `remaining` só diminui. **Aviso perdido** entra pelo que "Minhas
      vendas" mostra e, na ordem que sumiu da lista, pelo Histórico. Aviso que não fecha a conta não
      é gravado: vale a lista da próxima olhada.
    - **Cancelamento:** procura a linha pelo que resta e só fecha no livro com a lista de depois
      dele. Trocou uma parte no meio: não reposta, a próxima olhada refaz o plano.
    - **Motor:** o ouro da parte vendida fica reservado para a recompra dela, que só sai quando a
      ordem acaba. Resto fora de 5/10/15/50 não é repostado: sai do book quando a ordem precisaria
      se mexer. Sobra de menos de 5💎 no estoque completa a próxima venda, se tem lucro no preço.
    - **Preço mudado à mão** ("Baixar preço", novo no jogo): o livro segue o total que a lista mostra.
    - **Fechada no livro e ativa no jogo** (uma parte lida como a ordem inteira por um keeper
      anterior, ou o dono que a renovou): aparece no painel como as de fora e avisa uma vez.
    - **Sobra de menos de 5💎 esperando a recompra** não tira o lugar de uma compra maior: espera uma
      vaga livre.
  - **Telas de 28/12.** O jogo trocou a janela do Mercado, e o keeper parou de achar as abas às 08:23
    de 29/12. Lido no pacote público do cliente e conferido na tela do dono (só leitura):
    - 4 abas `.slTab[data-tab]`: buy, exchange, orders e deals; dentro de buy e deals, as telas
      `.mkTelaBt[data-tab]` (showcase, skins, picks, history; mine, offers). Os scripts procuram
      pelo `data-tab`, não pelo nome. Clicar na tela já aberta não pede os dados de novo: o keeper
      passa por uma vizinha e volta.
    - Câmbio: o formulário pede quantos 💎 e o preço de CADA um (o total tem de ser múltiplo). O
      outro formulário, "Comprar na hora", leva as ofertas mais baratas: nunca é tocado.
    - "Trocar" virou "Comprar"/"Vender" com a quantidade; o keeper escreve a que quer e só confirma
      se o resumo e o botão dizem exatamente ela.
    - Vitrine sem botão de buscar e com a moeda dentro de "Filtros". Cada passo espera a resposta do
      anterior, porque o feed lê toda página que chega. Página vazia só vale se a tela também mostrou
      vazio, e o mesmo nos pedidos (27/12: 5 pedidos abertos lidos como nenhum).
    - Anunciar item: a duração começa em "1 dia" e o RESUMO não fala dela. "2 dias" é conferido ligado.
    - **Cancelar câmbio:** a linha é achada pelo tamanho com que a ordem nasceu ("Vendido: 4 de 10") e
      pelo preço. Com uma ordem do dono igual, não cancela nenhuma.
    - **Recusa por escrito** (`refused`, em `ui.py`): só as frases do jogo que garantem que nada foi
      feito viram "recusado". Falha de conexão continua incerta, e quem decide é o protocolo, e
      "Requisição inválida." também (o cliente a escreve quando não conhece o formato da resposta).
      "Calma" (muitas ações seguidas) para os anúncios da olhada e volta em 2 min. Quem perde a
      corrida por um anúncio só recebe um aviso amarelo, com o modal já fechado: conta como recusado.
    - **Ordem cancelada sem a nova no lugar** (recusa, tela, lista que não veio): volta em 2 min. Se o
      livro ainda tem a cancelada aberta, as chaves esperam: o ouro que voltou é da recompra.
    - **Preço baixado à mão e vendida antes da olhada:** o livro usa o total que o jogo pagou.
    - **Prova:** o cliente de verdade do jogo, inteiro, no Edge sem janela, contra um servidor de
      mentira em 127.0.0.1 (nada chega ao jogo). Fica fora do repositório, porque tem o código do
      jogo: `D:\MUHBIANCO\_refs\leveling-bancada` (`LEIAME.md`). Os testes daqui usam um DOM de
      mentira (`tests/mini_dom.py`).
  - **Pausas (25/12, dono: "temos um timer crescente... isso é decisão minha"):** o ritmo não muda;
    `PauseMeter` só mede. Enquanto o timer não venceu, a espera é dele, mesmo com o mercado
    impedido; o que passa disso é de quem impediu. O intervalo em andamento vai para `meta` de
    minuto em minuto, e o buraco de um reinício conta como keeper fora do ar. Com o teto de 15 min,
    o timer sozinho nunca dá uma pausa de mais de 20.
  - **Sem confirmação:** para o ciclo e não chuta; o próximo lê antes de agir. O post incerto
    (estouro de tempo ou jogo calado) é procurado em Minhas vendas e adotado no livro; sem ele
    em 10 min, é esquecido.
  - **Prazo por passo (29/11, 3 estouros na 1ª meia hora com o container no teto de CPU):** o
    JS recebe o prazo e não clica em nada irreversível depois dele; o Python espera o prazo +
    20 s. Erro repetido aparece no painel com o passo e a contagem.
  - **Livro recusou uma ordem que está no jogo:** desliga a chave do mercado e avisa.
  - **Correio (dono, 29/11):** é o começo de todo ciclo e sai tudo de uma vez ("Reivindicar
    tudo"), inclusive carta de venda de item e a Recompensa Diária. A reivindicação seletiva da
    trade 1 saiu. Na primeira hora ao vivo o ouro das vendas ficou no correio e o motor parou de
    recomprar por "sem capital de giro livre".
  - **Cadência (regra 15, explicada pelo dono em 29/11):** postou, olha em 2 min. Toda olhada lê
    o correio e o book ("o único gatilho de movimento não é o correio"). Carta no correio = encheu
    ordem; ação no book = reposicionar/repor/recomprar: as duas voltam a 2 min. Nada disso = olha
    em 4, depois 8, até 15 min. Os 10 min fixos da F1 e o "topo do book mexeu = 2 min" saíram.
  - **Janelas do jogo (dono, 29/11: "pode fechar as janelas que aparecem e que não vai usar"):**
    o progresso offline que abre a cada reconexão ("Enquanto você estava fora…") e os popups de
    evento ficavam sobre o jogo. O preparo fecha pelo ✕/"Decidir depois" da própria janela (parte
    do título, sobe até o fechar dela, para antes da tela inteira), nunca em .slScreen nem em
    pagar/comprar/abrir/aceitar/confirmar. Bancada: `tests/fixtures/market/popups.html`.
  - **Tela remota:** não pausa mais (o dono assiste por ela).

### F2b — Chaves do painel e rotina de masmorras (29/11)

- **Chaves:** "Mercado" e "Masmorras" no card Rotinas, desligadas até o dono ligar, gravadas no
  `routines.json` do slot.
- **Masmorras:** a rotina da trade 1 (`dg.js`) portada para `app/routines/`.
  - Gasta todas as chaves da bolsa: as 4 de pedra, depois a ordem da trade 1, e o Rei da Ruína
    por último.
  - Chefe: entra com MAX lutas e sai no "Voltando" ou no Portal Vermelho, e já entra na próxima.
  - Grupo: o auto-masmorra encadeia e só sai em portal.
  - **Melhorias sobre a trade 1:**
    - não espera o portal (sai assim que o boss morre);
    - teto de 3 min por chefe e 5 min por corrida;
    - voltou do restart dentro da masmorra: acompanha até o fim;
    - saíram com chave sobrando: desliga a própria chave;
    - cada corrida vai para o livro, com as pedras ganhas.
- **Pausa do mercado:** o mercado pausa enquanto há chave sendo gasta (pedido do dono: "se não o
  robo não vai ter tempo de fazer chave e mercado"). As duas rotinas dividem um lock da página, e
  o mercado confere a pausa de novo depois de pegar a tela.
- **1ª vez ligada (29/11, 21:18–21:25, desligada pelo dono):**
  - O personagem caçava em grupo. A rotina leu o botão "Sair da caçada" como masmorra, acompanhou
    a caçada por 180 s e saiu dela ("? passou de 180 s; saindo"). Nenhuma chave foi gasta.
  - O ping do jogo ficou em 11 a 25 s: duas vagas no teto de 2,5 CPU, com os efeitos no "alto".
    O mercado deu 6 timeouts seguidos e a masmorra deu "tela interrompida".
- **Ajustes (dono: "pode fazer os ajustes pra todos slots do keeper"):**
  - masmorra só pelo contador do HUD;
  - na caçada comum, com 5 chaves ou mais, guarda a caçada, sai, gasta e volta para ela;
  - efeitos do jogo no "baixo" em todos os slots;
  - teto de CPU 3,5.
  - No ar às 21:45 (pipeline #31): o ping caiu de 11–25 s para 0,8 s.
- **2ª vez ligada (21:49, com o personagem na cidade):**
  - O painel ficou em "Carregando…" e deu um "sem_aba"; a rotina se acertou sozinha na tentativa
    seguinte.
  - Entrou na Colmeia Rubra (grupo) "com o grupo": o dono é o líder, e os três membros entraram
    junto.
  - Fez uma corrida (93 s) e voltou à cidade com 36 chaves. A chave "Auto-masmorra" da entrada
    vinha desligada no perfil do keeper. A rotina leu isso como "alguém saiu" e desligou a própria
    chave.
  - Conserto: liga o Auto-masmorra antes de entrar. Quem começou na cidade e gastou chave vai para
    a caçada do grupo pelo botão do HUD.
  - **Dono (29/11 à noite): "é sempre sozinho, nunca em grupo".** A entrada em masmorra de grupo é
    por "Entrar sozinho" (`.slDgSoloBtn`), nunca por "Entrar com o grupo".
- **3ª vez ligada (30/11 06:48, o personagem na Fenda Dimensional com o grupo):**
  - "sem_aba" de novo (a janela nasce antes das abas, CPU no teto); a tentativa seguinte abriu.
  - A caçada não estava no atlas das caçadas (`.slAtlasLive` só existe na aba da caçada atual), e
    a rotina não saiu: "não achei a caçada atual".
  - **Dono: "nunca vou ficar parado na cidade… o robô precisa ser onipotente. Após as chaves
    acabarem, o robô clica em voltar para caçada pra meu herói voltar pro grupo".**
  - Conserto: sai de qualquer caçada; a volta é primeiro pelo botão "Ir para a caçada do grupo" e,
    sem grupo caçando, pelo atlas (só a caçada comum). As abas são esperadas até 6 s, e a saída
    aceita outro texto de confirmação (ou nenhuma), conferida pelo HUD.

### F3/F4 — Materiais no ar (30/11)

Pedido do dono (30/11): "a compra de chaves que dropam pedra (4 masmorras), comprar até 200 chaves
quando tiver ouro sobrando; toggle pro script consumir todas as chaves da minha conta; no final, a
toggle desliga e o herói volta pra caçada em grupo; vender as pedras a preço competitivo".

- **Onde:** `app/market/materials.py` (plano e trava, funções puras), passo `_materials` do runner,
  scripts de tela em `ui.py` (portados do `rt.js` da trade 1, que anunciou Pedra e pediu chave ao
  vivo de 21 a 27/11) e a tabela `goods` do livro (anúncios e pedidos que o robô criou).
- **Quando:** só ao vivo e só nas olhadas em que o câmbio não agiu (o ouro dele vem primeiro), a
  cada 30 min, ou a cada 5 com pedra na bolsa.
- **Leitura pelo protocolo:** a tela só dispara a busca; a vitrine vem em `MarketPage`, os pedidos
  de todo mundo em `MarketOrderPage` e os do robô em `MarketMyOrders`.
- **Pedra (até 03/12):** tudo o que está na bolsa, por 2 dias, a 1 abaixo do menor anúncio em ouro
  de outro jogador (piso 150k). Anúncio isolado mais de 10% abaixo da mediana dos 5 mais baratos
  não dá o preço (30/11, revisão: um anúncio de 1 pedra puxaria a bolsa inteira). Anúncio do robô
  mais de 5% acima disso por 6 h saía e voltava mais barato. Cancelar pedido de chave com outro
  igual na tela (mesmo nome e preço, pode ser do dono) recusa ("ambiguo"), como já fazia o anúncio.
- **Pedra a 1💎 (04/12, dono: "acho que não vale mais a pena vender pedra de encantamento no ouro.
  vamos sempre vender a 1 diamante cada").**
  - Sempre 1💎 cada, por 2 dias, em lotes de 10. A taxa de 10% em 💎 arredonda para cima por
    anúncio (`ceil(total × 0,10)`, lido no formulário e no bundle em 04/12): 1 pedra rende 0💎, 7
    rendem 6💎, 10 rendem 9💎. O resto fica na bolsa até juntar 10. O anúncio prende 1💎 de
    garantia, devolvida no fim.
  - O RESUMO tem de mostrar ×quantidade, o preço e "Você receberá | <líquido>", com o botão da
    moeda ligado (relido depois do clique: ele redesenha os botões).
  - Anúncio de Pedra do robô em ouro sai da vitrine, um por olhada; o em 💎 fica (1💎 é o menor
    preço, não há o que reprecificar). A venda em 💎 não depende da busca da vitrine.
  - O 💎 das vendas chega pelo correio e fica na carteira, fora dos lotes do câmbio.
  - O preço em ouro continua lido só para o teto da chave (0,818 × Pedra em ouro), o conservador.
    Na leitura de 04/12 havia ~2.100 pedras a 1💎 na vitrine, e das 100 vendas mais recentes do
    mercado (48 min) 5 foram de Pedra em ouro (88 pedras a 273k–275k) e nenhuma de Pedra em 💎.
  - Trava: G4 Pedra só a 1💎 e em lote de 10, até o que há na bolsa.
  - **Revisão do patch (04/12):**
    - **Moeda conferida duas vezes.** 10 pedras a 1 de ouro dão o mesmo "Você receberá | 9" do
      anúncio a 1💎, e a Pedra vale mais de 250k de ouro. Além do botão "Diamante" ligado, o
      RESUMO tem de trazer a linha "Garantia do anúncio", que só vem com preço em 💎 (captura de
      29/11). Os números do RESUMO valem inteiros: "×10" não passa por "×100", nem "| 9" por
      "| 90".
    - **Rede de baixo.** Se mesmo assim o jogo criar o anúncio de Pedra noutra moeda, o robô tenta
      tirá-lo da vitrine na hora, não o põe no livro, desliga a chave Mercado e deixa um ALERTA
      nos eventos. Com outro anúncio de mesmo nome e preço na tela a retirada é recusada
      ("ambigua") e o alerta pede para tirar à mão.
    - **Garantia de 1💎.** Sem 1💎 livre na carteira (tudo à venda no câmbio) a Pedra espera, com
      nota no painel; a trava recusa com G3. O jogo recusaria o anúncio, e uma janela de erro
      pararia o mercado. A baixa do livro já conta essa garantia (`_held_outside`).
    - **Olhada de 5 min só com lote.** A olhada rápida de materiais existia para anunciar a bolsa
      inteira. Com o resto de 1 a 9 pedras parado na bolsa ela rodaria a volta inteira das buscas
      a cada 5 min para sempre; agora só vem com 10 ou mais pedras. Sem lote, 30 min.
    - A taxa é calculada em conta inteira (`MARKET_FEE_PERCENT`), sem arredondamento de ponto
      flutuante.
  - **Em aberto, para o dono:**
    - **Liquidez.** A leitura de 04/12 do próprio patch: ~2.100 pedras a 1💎 na vitrine e
      nenhuma venda de Pedra em 💎 nas 100 mais recentes. Anúncio que não vende volta pelo correio
      em 2 dias e é anunciado de novo.
    - **O ouro das chaves não volta em ouro.** As chaves seguem compradas com ouro (até 200) e a
      Pedra só sai em 💎, que fica na carteira fora dos lotes do câmbio. Se a Pedra não vender, o
      ouro gasto em chave fica parado em pedra; se vender, vira 💎 que o robô não gira.
    - **Um anúncio por lote.** Durante o auto-masmorra a bolsa enche aos poucos e cada 10 pedras
      viram um anúncio, cada um com 1💎 de garantia e uma vaga (a conta tem 50, o câmbio usa 12).
- **Pedra de volta ao ouro (06/12, dono: "vamos reverter aquela decisão de vender pedra de
  encantamento em cristal, não está vendendo. vamos voltar a seguir a regra antiga, olhar o valor e
  anunciar. a compra de chaves segue igual").**
  - O que a 1💎 deu: de 04/12 14:07 a 06/12 05:56 venderam 100 pedras em 5 anúncios (10, 10, 60,
    10, 10), 90💎 líquidos; os de 10 saíram em 5 a 42 min (um em 20 h). Depois parou: em 06/12 à
    noite havia 100 pedras a 1💎 na vitrine (30 há 27 h, 60 há 18 h, 10 há 2 h), com a bolsa
    recebendo ~88 por dia contra ~47 vendidas. O dono tirou todas à mão em 06/12 à noite.
  - Volta a regra de até 03/12: tudo o que está na bolsa, por 2 dias, a 1 abaixo do menor anúncio
    em ouro de outro jogador (o isolado mais de 10% abaixo da mediana dos 5 mais baratos não
    conta), piso 150k; sem nenhum, a regra fixa (Pedra a 350.000). Anúncio do robô em ouro mais
    de 5% acima disso por 6 h sai e volta no preço do momento. A olhada de 5 min volta a vir com
    qualquer pedra na bolsa (em ouro não há lote).
  - Anúncio do robô em 💎 sai da vitrine (dono, 06/12, quando o robô ainda no código velho
    anunciou de novo a 1💎 as pedras que ele tinha tirado: "vamos precisar cancelar mesmo"),
    todos, do mais antigo para o mais novo, até o teto de 3 ações da olhada; as pedras voltam
    pelo correio e vão em ouro. Na tela, o preço "1" aparece em quase toda linha ("1d"): em 💎 o
    cancelamento confere preço e quantidade como números inteiros, e as linhas iguais (dois
    anúncios de 10 a 1💎) só se aceitam se forem todas do robô (`maxRows`); qualquer uma delas que
    o jogo cancelar conta. Sem a linha, o evento traz o que a tela mostrou.
  - Fica do patch 15: o formulário com moeda e quantidade (o botão "Ouro" ligado é conferido, e o
    jogo pode lembrar a última moeda), a rede de baixo (anúncio criado noutra moeda: tira, desliga
    a chave Mercado e deixa um ALERTA) e o evento de venda em 💎 para o que ainda vender.
  - Trava: G4 Pedra só em ouro, nunca abaixo de 150k nem além da bolsa. Chaves sem mudança.
- **Chaves:** alvo de 200 somadas (bolsa + o que falta chegar dos pedidos do robô). Teto 0,818 ×
  Pedra; 1 acima do melhor pedido alheio; sem rival, 70% do teto. A falta se divide entre as
  chaves, da mais barata para a mais cara. Ouro: acima da base e fora das recompras que esperam.
  Pedido passado por rival sobe 1 vez por hora; pedido acima do teto novo (a Pedra caiu) sai.
- **Id da chave:** o id da chave na bolsa só é usado depois de aparecer no protocolo junto com o
  nome (pedido ou anúncio). Com o id errado a bolsa leria 0 e o robô compraria sem parar. O
  Colosso e o Minotauro ainda não tinham sido vistos em 30/11.
- **Trava (`materials.check`):** G4 chave até o teto, até 200 e dentro do ouro que sobra; Pedra
  nunca abaixo do piso nem além do que há na bolsa; G5 cancela só o que está em `goods`; G6 só
  anuncia Pedra; até 3 ações por olhada.
- **Masmorras:** a chave do painel virou "gaste todas agora". Acabaram as chaves, o herói volta
  pela "Ir para a caçada do grupo" e a rotina desliga a própria chave; ligada sem chave, desliga na
  hora. O mínimo de 5 chaves para sair da caçada caiu (era para não sair a cada chave que cai com a
  chave ligada para sempre).
- **Bancada:** até 28/12, uma página imitada (`materials.html`); desde 29/12, o cliente de verdade do
  jogo contra um servidor de mentira ("Telas de 28/12", na F1).
- **Ajustes do dono (30/11, "isso não pode ficar de fora"):**
  - **Vitrine ordenada:** lida ao vivo em 30/11 (filtro "LEVEL mín 4" do dono escondia chave e
    Pedra; ORDENAR é um `select` com "Menor preço"; a moeda é o `button.mkSegMoeda` com a imagem
    "Ouro", que o "Limpar filtros" volta para "Todas"). A busca limpa, põe Ouro e "Menor preço".
    Sem ordenar e com mais anúncios do que a página (24), a cotação espera.
  - **Chave anunciada na vitrine:** comprada até o teto, da mais barata para a mais cara, dentro
    da falta para 200 e do ouro que sobra. Anúncio mais barato que o nosso pedido da mesma chave
    tira o pedido antes da compra. Detalhe lido ao vivo: "vendido por …", `input.mkQtdCompra`,
    TOTAL, "Fechar" e `button.mkComprar`; o script confere tudo e fecha sem comprar se não bater.
    A compra chega como `MarketBought`.
  - **Ouro dos pedidos:** o câmbio vem primeiro. Com recompra esperando ouro, ou com vaga de compra
    do câmbio sem ouro nem para um lote de 5 no topo, o pedido de chave que mais segura ouro sai
    (um por olhada) e nada de chave entra.
- **Fora:** as escadas de 70/80/90% da seção 6 (o pedido pesca a 70% do teto só sem rival).
- **Mudanças do dono em 01/12 (substituem o "1 acima do rival" e a pesca acima):**
  - **Pedido no teto, igual para as 4 chaves.** Palavras do dono: "não tem pq tentar comprar
    chave a 100k" e "nossa busca por chave segue o valor de lucro, não o valor das chaves".
    - O pedido sai no teto pelo lucro da Pedra (0,818 × Pedra), sem pesca nem "1 acima do rival".
    - Pedido aberto mais de 2% abaixo do teto sobe para o teto: um por olhada, com 1 h no book e
      ouro para a diferença.
    - A falta vai primeiro para a chave que temos menos.
    - `pesca_fracao` do cérebro fica no esquema, sem efeito.
  - **Regra fixa sem referência.** Vitrine lida e sem anúncio de Pedra em ouro de outro jogador:
    chave a 180.000 (e, até 03/12, Pedra à venda a 350.000). Volta a regra pela Pedra quando
    aparece anúncio. Busca que não voltou não usa a regra fixa: nada de chave.
  - **Log da vitrine.** Cada busca vai ao log com quantos anúncios em ouro vieram e o menor preço,
    ou com o motivo da falha. Motivo: em 01/12 o preço da Pedra sumiu por horas e não dava para
    saber se a vitrine estava vazia ou se a busca falhava.

### Chaves: o estudo de 24/12 (substitui o teto de 0,818 × Pedra e a pesca)

Dono, 24/12: "não estamos conseguindo pescar chave nenhum nesse valor... veja o historico de vendas e
veja quão agressivo precisamos ser. vou reforçar, antes de automatizar isso no keeper, manualmente eu
conseguia comprar chave a 90k cada..." e, depois da proposta, "Sim, implementa".

- **Onde a chave sai (vitrine, 14 dias, sem repasse entre amigos):** 0 abaixo de 88.000; 1.051 a
  88-90 mil; 1.360 a 90-100 mil; 236 a 100-115 mil; 2.681 acima. Em pedido, uns 8 momentos de venda
  em 16 dias. As compras do dono a ~90 mil (770 Ogros em 17-18/12) foram quase todas na vitrine.
- **Quanto a chave rende:** 0 ou 3 Pedras (o pacote é garantido na 3ª vitória seca), 1,297 na média
  de 1.990 corridas (Ogro 1,31, Matriarca 1,21, Colosso 1,31; do Minotauro só 2). Com a taxa de
  10%, empata em 1,167 × Pedra. Conta com as pedras da guarda pelo preço cheio; só com as vendidas
  (70%), o caixa empata em 0,82 × Pedra.
- **Por que não comprava:** teto de 0,818 × 89.000 = 72.802; anúncio dentro do teto ignorado com as
  400 cobertas por pedidos; e o ouro (o das vendas de cristal fica para as recompras).
- **Regra:** no README, "Preço das chaves". 100.000 e 90.000 são escolhas do dono, não do robô.
- **Recusado na revisão:** teto só pelas medianas (com as compras a 90 mil saindo da janela, iria a
  134 mil em 25/12); pedido em escada automática até 100%; seguir pedido de 5 chaves (cobrir por 1
  deixa o rival nos levar ao teto e vender para nós); referência rápida de 12 h.
- **O que não dá para prometer:** no replay dos 16 dias, 78% das chaves vieram de dois momentos
  (17 e 23/12); dia comum, 15 a 28. Os parâmetros foram testados nos mesmos dias em que saíram.
- **Risco:** 400 chaves a 100.000 perdem 2,6 mi com a Pedra a 80.000 e 11,9 mi a 60.000 (sem
  precedente na fita).

### Insígnias e núcleos: estudado de 22 a 27/12 e removido em 29/12

**Removido (dono, 29/12: "se realmente não ter mercado ali. vamos remover do keeper").** O que a
coleta mostrou:
- comprar 10 Marechal na vitrine e montar empata: lucro mediano perto de 0 💎 por núcleo;
- a margem está no pedido de compra (Marechal de 2,1 a 2,5 mi: 7 a 10 💎 por núcleo vendido a 25),
  mas 10 unidades levam ~18 h só com o maior lance, que um jogador cobre em horas;
- o núcleo caiu de ~35 para 25 a 27 💎 em 24/12, com a vitrine de 21 para ~110 núcleos; dá para
  vender 1 por dia, 3 no limite; Comandante quase não aparece.
- Renderia ~7 a 10 💎 por dia contra ~35 do câmbio, disputando ouro com as chaves. A coleta gastava
  ~275 buscas e ~17 min de tela por dia. O código está no histórico do git (commit ebe9826).

O levantamento que abriu o estudo, de 22/12:

Dono, 22/12: "nossa missao é pescar insignias baratas no mercado pra gerar nucleos e vender nucleos
que está custando 40dd em media [...] avalie tanto a vitrine como tbm os pedidos de compras".
Lido na tela da vaga 1, entre 16:25 e 16:40:

- **Fusão** (Forja → Fundir → "Trocar insígnias"): 10 Comandante = 1 Marechal; 10 Marechal = 1
  Núcleo do Monarca; 2 Núcleos do Monarca = 1 Núcleo Absoluto. Sem chance de falha nem custo.
- **Vitrine:** Marechal a 4.699.999 (22), 4.750.000 (28) e 4.760.000 (17) de ouro, e a 5 e 6 💎;
  Comandante de 413.821 a 434.222 (~200); Núcleo a 43 💎 (6), 45 e 48, e a 64 a 66 mi de ouro;
  Absoluto a 150 e 160 💎.
- **Pedidos abertos:** Marechal a 3.500.000 (5), 1.721.000 (10) e 1.720.000 (15); Comandante a
  108.000 (50); Núcleo a 21 mi, 20 mi e 24 💎. O jogo aceita pedido em ouro ou em 💎.
- **30 dias, pelo formulário "Novo pedido":** Marechal em ouro 1.063 vendas (mediana 4,625 mi), em
  💎 232 (mediana 7); Núcleo em 💎 402 (mediana 61), Absoluto em 💎 11 (mediana 65).
- **Câmbio:** 1 💎 compra a 1,699 mi e vende a ~1,62 mi (em 08/12, 0,71 mi).
- **Conta:** 10 Marechal da vitrine custam 47 mi (29 💎); o núcleo a 42 rende 37 💎, ~60 mi: +28%.
  A insígnia ficou parada em ouro enquanto o ouro perdeu valor; o núcleo em 💎 vem caindo atrás.
  Com a insígnia a 4,7 mi, a conta empata com o núcleo a ~33 💎.
- **Chave própria (dono, 22/12: "SIM, CHAVE PROPRIA"):** "Insígnias e núcleos" (`cores`), embaixo
  de Chaves e pedras, desligada até o dono ligar; roda com a chave Mercado ligada, depois das
  chaves e pedras.
- **Chave só em ouro (dono, 22/12: "nao podemos comprar chaves com diamante, perderiamos
  dinheiro"):** a busca e a compra das chaves ficam como eram; só a olhada das insígnias confere que
  os pedidos em 💎 estão na lista (o filtro do jogo já abre em "Ouro e diamante").
- **O caminho pelo Comandante entra na conta (dono, 22/12):** 100 Comandante fazem o mesmo núcleo.
  Nos 3 dias até 22/12 saíram a 0,19 mi em pedido (150) e a 0,35 mi na vitrine (82); o Marechal, a
  4,57 mi na vitrine (205) e a 2 💎 ou 1,5 a 3,5 mi em pedido (136). O núcleo saiu a 35 💎 na
  mediana da vitrine, não a 40.
- **O que falta saber (o estudo responde):** quantos núcleos saem por dia nos preços de agora, a
  queda dia a dia, quanto tempo um anúncio espera e quantas insígnias caem em pedido e a quanto.

### F2c — Depois do estudo do mercado (13/12)

Pedido do dono (13/12): "ao invés de só colocar ordem, começar a encher as ordens dos outros
players [...] lucrando enchendo ordem também". O estudo de 08 a 13/12 (`study.db` da vaga 1)
respondeu que tomar ordem dos outros para fechar a recompra perde, em média, ~12% por 💎 contra
esperar o lance encher; a alavanca é o tamanho (a venda de 5💎 é a que menos enche). Entrou:

- **Ordem cruzada:** só a ordem do lado errado do book (venda abaixo do lance de verdade, lance
  acima da venda de verdade), até 50💎, uma por olhada, 2/h e 6/dia, nunca de amigo, dentro de
  ±15% do meio; G11 na trava. Pelo "Trocar" do câmbio, com o confirm conferido número a número.
- **Tamanhos:** venda em 10, 50, 10, 10, 5, 50, juntando lotes de 5 com lucro no degrau quando não
  há um lote do tamanho; recompra do tamanho do lote (G8 recusa a maior).
- **Lucro em cristal em ordem própria:** o crédito dos lotes compra 10 (ou 5) no topo, até 2
  abertas, sem o ouro das recompras que esperam. Em 13/12 eram 14,7M de crédito parado.

Fica para depois, com dados: o robô tomar ordem justa quando o estudo mostrar o contrário.

### F3 — Correio e materiais

- **Decisões do dono (29/11):**
  - **Alvo de chaves: 200 no total** (as 4 de pedra somadas, a mistura pela mais barata). Abaixo
    disso, pedidos de compra vivos e competitivos (1 acima do melhor pedido alheio da mesma chave,
    teto 0,818 × pedra). Substitui o "100 de cada" da regra 11.
  - **Pedra: vende tudo o que houver na mochila** a preço competitivo (1 abaixo do menor anúncio
    em ouro; piso 150k).
  - **Prioridade do capital: mercado (câmbio) primeiro.** "Pedra dá mais dinheiro mas depende de
    chave, e chave pode ficar muito tempo sem encher": as chaves usam o ouro que sobrar.
  - Com a rotina de masmorras ligada o mercado pausa; ao voltar, repõe as chaves (estoque < 200) e
    anuncia as pedras que caíram.
- **Sonda dos formulários (29/11):** "+ NOVO PEDIDO" e "ANUNCIAR" nunca tinham sido abertos. Uma
  sonda única no keeper abria os dois, descrevia campos e botões e fechava sem enviar. Saiu em
  29/12: os formulários mudaram e os scripts conferem cada campo.
  - **Sonda 1 (15:49, `probe-forms.json`):** "Novo pedido de compra" = `.slModal.mkModalCard`;
    o 1º passo é só a busca do item (`input.mkBuscaInput`, "Nome do item…"); "PUBLICAR PEDIDO"
    (`.mkComprar`) fica desabilitado até preencher. "Anunciar no mercado" =
    `.slModal.mkModalCard.largo` em 3 passos: mochila (`.mkTile`, busca "Buscar pelo nome", 101
    páginas), preço (moeda `.mkSegBt` Ouro/Diamante, `input.mkPrecoInput`, "Somente oferta",
    quantidade "de N", duração `.mkDuracao` 6h/12h/1 dia/2 dias) e "CONFIRMAR ANÚNCIO"
    (`.mkComprar`). Os dois fecham em "Cancelar".
  - **Sonda 2 (`probe-forms-2.json`):** digita "Chave do Ogro Tirano", escolhe a sugestão exata
    e lê o formulário; na mochila seleciona a Pedra de Encantamento (ou uma chave) e lê o passo de
    preço. Cancela nos dois.
- **Popup de evento (29/11):** o ✕ do "Evento de guilda" não é `<button>` e fica direto no fundo
  de tela inteira; o fechamento vale para elemento folha com ✕ e, no fundo de tela inteira, só
  para o filho direto. O que não fechar aparece no evento com o pedaço do HTML.

- **Escopo:** reivindicação seletiva, venda de pedra, devoluções e pedidos de pedra.

### F4 — Pescar chaves

- **Escopo:** escada de pedidos seguindo o preço da pedra, reposição pelo uso e compra na vitrine
  abaixo do teto.

### F5 — Cérebro

**Feita em 01/12/2026** (branch `mercado/fecha-coliseu`; o dono pediu "F5 inteira de uma vez").
Código em `app/brain/`:

- **Gatilhos** (`triggers.py`, os da seção 7) e a janela desconhecida. Os do mercado que caem a
  menos de 20 min da última chamada esperam e vão juntos; no máximo 12 por dia. A pergunta do dono
  e a janela não esperam (janela: até 6 por dia, a mesma só depois de 6 h).
- **Chamada** (`client.py`):
  - SDK `anthropic==2.13.0`, que manda a versão de API 2026-10-21;
  - `messages.create` com `output_config.effort` e o esquema em `output_config.format`, validado
    no código. O `parse` do SDK perde o uso quando a resposta vem cortada, e o custo dela tem de
    entrar no teto;
  - prazo de 300 s por tentativa e 900 s no total. O plano dizia 120 s, mas o `xhigh` pensa mais
    que isso;
  - 2 tentativas do SDK;
  - sem `fallbacks`: a doc recomenda o parâmetro para o Fable 5.2, e a recusa é rara aqui.
- **Botões com faixa e validade** (`advice.py`):
  - cortes no código;
  - o motor lê `engine.Knobs` (padrão = constantes de antes);
  - o teto de compra nova entra no `fresh_ceiling` (o menor vale; a trava confere o mesmo);
  - as chaves usam frações do preço da Pedra (de 1,0 a 1,167, até 100.000; desde 24/12).
- **Modo conselho:** com a chave "Aplicar sozinho" desligada, o ajuste espera o "Aplicar" no
  painel e vence em 6 h. "Desfazer ajustes" volta o motor ao padrão.
- **Teto:** antes de cada chamada, o gasto medido do dia e do mês (fuso do Brasil) mais US$ 0,25
  de reserva tem de caber em US$ 2,30 e US$ 70. A trava de disparo é de 60 por hora.
- **Registro:** `llm_calls` no livro (modelo, tokens, cache, latência, custo, `request_id`,
  `stop_reason`, resposta, estado), mais `brain_knobs`, `modal_rules`, `brain_questions` e
  `brain_marks`. Só tabelas novas: o `SCHEMA_VERSION` segue 2, e o rollback de imagem abre o
  arquivo.
- **Painel:** chaves "Cérebro" e "Aplicar sozinho" no card Rotinas, com custo do dia e do mês,
  conselho esperando, ajustes em vigor, janelas aprendidas, pergunta, últimas chamadas e a medição
  (lucro por hora dos ciclos com ajuste em vigor e sem, 7 dias).

**Coliseu sem parar o mercado** (dono, 01/12, aprendido na trade 1: "durante o coliseu o menu
não fica visível; é necessário apertar esc"). Na luta da liga automática, o jogo marca o
`<html>` com `twBattle`, e o CSS dele esconde o menu do HUD (`.slHudMenu{display:none}`). Assim
somem os botões do dock por onde o robô abre o Mercado e o Correio. Não é caso para o Claude: é
regra de tela, decidida no código.
- O Mercado e o Correio abrem pelo menu geral do jogo (`.slGm`, `button.slGmItem[data-id]`).
  Primeiro pelo clique no botão "Menu" do HUD (`button.slHudQbMenu`), que chama a mesma função
  do Esc. Sem o botão, vai o Esc sintético, como os cliques.
- O evento avisa uma vez por luta.
- Fechar (revisão de 01/12, dono: "quando eu entro em pvp o menu some, então precisa apertar esc
  pra fechar as janelas"): Mercado e Correio fecham pelo ✕ e o robô confere que fecharam. Se a
  janela continua aberta, vai o Esc do jogo. Se o Esc abriu o menu geral em vez de fechar, o
  clique no fundo fecha o menu e o passo diz "janela_aberta".
- As masmorras esperam a luta acabar. Sair, entrar ou voltar no meio dela mexeria no Coliseu.

**Para ligar:**
1. A `ANTHROPIC_API_KEY` entra no arquivo de segredos com `infra/install-secrets.sh --anthropic`
   na hel1. O script pede a chave sem eco, e o valor nunca passa pelo Claude. O keeper relê o
   arquivo a cada uso, então não precisa reiniciar.
   - **Nunca no Env da stack.** O Env aparece no Portainer e no `docker inspect`, e antes do
     `app/procenv.py` o Chromium herdava a variável.
   - Em 01/12 ela ficou no Env por algumas horas, até o dono avisar.
2. Depois do deploy, ligar "Cérebro" no painel. A 1ª semana fica em modo conselho ("Aplicar
   sozinho" desligado).
3. Validar a 1ª chamada real: custo e tokens no painel, `request_id` no log
   (`brain call model=...`). Os testes simulam a API e não pegam erro de parâmetro.

### F6 — Operação

- **Escopo:**
  - backup do livro no B2;
  - alertas no painel;
  - README e memória atualizados.

### Testes

- **Motor e guard:** funções puras com casos de borda:
  - venda abaixo do custo;
  - base;
  - tetos;
  - pivô;
  - guerra de +1;
  - parede;
  - página 1 contra preço mínimo.
- **Decodificador:** fixtures reais do F0.
- **Interface:** página do mercado imitada servida por `page.route` na origem do jogo, no
  container (como o teste do login de 10/11).
- **CI:** o de sempre (ruff, mypy estrito, pytest com teto de tempo).

## 10. Riscos

| Risco | Efeito | Mitigação |
|---|---|---|
| Jogo punir automação | conta principal | decisão do dono; sem disfarce; cadência contida; para em AFK e em modal estranho |
| Bug vender abaixo do custo, duplicar ou cancelar ordem do dono | perda | guard (G1–G10), id do robô no livro, reconciliação, sombra antes, teto de capital subindo por etapa |
| Interface do jogo mudar | ação errada | leitura pelo protocolo; checagem de cotação e resumo antes de confirmar; seletor que falha pausa |
| Bundle novo mudar o protocolo | leitura errada | descritores lidos do bundle da página; falha de decodificação → só leitura |
| Crédito da API acabar | api-agents dos clientes fora | teto duro de US$ 2,30/dia e US$ 70/mês pelo `usage` (dono, 29/11 à noite, no lugar do "sem teto" da P7); custo do dia no painel; trava de disparo de 60 chamadas/h |
| CPU da hel1 | tela remota e outras stacks mais lentas | decodificação filtrada; o mercado fica aberto só o tempo da ação; medir no F0 (L4) |
| Livro perdido | venda sem piso | backup no B2; reconstrução parcial pelo histórico do jogo |
| Guerra de +1 com outro robô | margem some | a cadência limita (no máximo 1 reposição por ordem por ciclo) e o piso/teto param a guerra; o painel mostra quem nos passou |
| Dono jogando pela tela remota | clique cruzado | tela remota = mercado pausado |

## 11. Decisões do dono (respondidas em 29/11)

As regras que saem daqui estão na seção 4b.

- **P1 — Base:** 100💎 + ~30M de ouro. O resto é capital de giro. Lucro é prioridade.
- **P2 — Vitrine:** pode comprar chave na vitrine quando compensar ("é raro, mas aparece").
- **P3 — As 4 chaves:** Ogro Tirano, Matriarca Tumular, Minotauro do Labirinto e Colosso Glacial
  (laboratório).
- **P4 — Margem:** sem margem mínima, "temos que lucrar". Fica o piso de custo + 1.
- **P5 — Pivô:** é o cristal comprado que perdeu a venda com lucro. A decisão de aceitar perda
  ficou com o Claude, que decidiu pelo histórico (seção 4b):
  - na venda, segura;
  - na recompra, volta ao mercado com perda ≤ 3% depois de 12 h, se a alta continuar.
- **P6 — Capital:** só respeitar a base. Todo o resto é giro, e a mão cresce com o capital.
- **P7 — API:** a mesma chave da api-agents e do study-bot. Revista em 29/11 à noite: o cérebro só
  é chamado por gatilho, com teto de ~US$ 70/mês (seção 7).
- **P8 — Reposicionar:** saiu da página 1, pode reposicionar. Os pedidos de chave seguem o preço
  da pedra.
- **P9 — Laboratório (F0):** feito em 29/11, só leitura. L7 e L8 (postar e cancelar de teste)
  ainda pedem ok.
- **P10 — Os 85💎:** são capital de giro, com o custo que já têm.
