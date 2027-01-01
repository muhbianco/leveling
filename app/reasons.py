"""Os motivos das rotinas em português, para o painel e os eventos (dono, 20/12: "Vamos melhorar só
os feedbacks mesmo. Todas as sessões: Masmorra, Mineração, Etc").

Os scripts da página devolvem um código curto (`sem_botao_do_grupo`, `sem_detalhe`); o jogador
via o código cru, entre parênteses, e não sabia se era com ele, com o jogo ou com o keeper. Aqui
cada código vira uma frase. Código novo sem frase sai com o texto genérico e o código no fim,
para o desenvolvedor achar (o teste `test_reasons` cobre os que os scripts devolvem hoje).
"""

from __future__ import annotations

PORTALS = {"vermelho": "vermelho", "azul": "azul", "dourado": "dourado"}
# O gancho do keeper na mina e no Trono (o jogo atualizado costuma mudar a página).
NO_HOOK = "o keeper não conseguiu se ligar ao jogo na tela (o jogo pode ter atualizado)"

TEXTS: dict[str, str] = {
    # A tela em geral (masmorras, mina e mercado).
    "sem_dock": "a barra de botões do jogo não apareceu",
    "sem_cacadas": "o botão Caçadas não apareceu",
    "sem_painel": "o painel do jogo não abriu",
    "sem_janela": "a janela do jogo não abriu",
    "sem_aba": "a aba certa do jogo não abriu",
    "sem_menu": "o menu do jogo não abriu",
    "sem_atlas": "o mapa das caçadas não abriu",
    "sem_dificuldade": "a dificuldade da caçada não apareceu no mapa",
    "sem_no": "a caçada não apareceu no mapa",
    "sem_no_atual": "o mapa não marcou a caçada atual",
    "sem_cacada_atual": "o mapa não mostrou nenhuma caçada atual",
    "sem_entrar": "o botão Entrar não apareceu",
    "entrar_desligado": "o jogo deixou o botão Entrar desligado",
    "sem_lado": "a escolha de lado não apareceu na tela",
    "sem_botao_do_grupo": (
        "o botão de voltar para a caçada do grupo não apareceu (o líder do grupo nunca tem esse "
        "botão)"
    ),
    "na_mina": "o herói está na mina",
    "sem_sair": "o botão Sair não apareceu",
    "sem_automatico": "não havia luta automática para parar",
    "automatico_ligado": "o jogo não parou as lutas automáticas",
    "sem_confirmacao": "a confirmação do jogo não apareceu",
    "afk": "o jogo está com o aviso de inatividade (AFK) aberto",
    "modal": "há uma janela aberta no jogo",
    "janela": "há uma janela do jogo aberta na frente",
    "janela_aberta": "a janela do jogo já estava aberta",
    "prazo": "a tela demorou demais e o keeper parou antes de confirmar",
    "resposta_invalida": "a tela do jogo respondeu algo que o keeper não entende",
    "não entrou": "o herói não entrou",
    "continua nela": "o herói continuou na caçada",
    "na masmorra": "o herói continuou na masmorra",
    # O Trono da Tormenta.
    "sem_trono": "o botão Trono da Tormenta não apareceu no menu Eventos",
    "sem_chefes": "os chefes do Trono não apareceram",
    "sem_chefe": "o chefe do Trono não apareceu",
    "grupo_com_outros": "o grupo do Trono tem outros jogadores, e o keeper só luta sozinho",
    "nao_saiu_do_grupo": "não consegui sair do grupo em que um estranho entrou",
    "sem_comecar": "o botão Começar a luta não apareceu",
    "sem_contagem": "o jogo não começou a contagem da luta",
    "comecar_desligado": "o jogo deixou o botão Começar a luta desligado",
    "sem_fechar": "o botão Fechar do fim da luta não apareceu",
    "ainda_no_trono": "o herói continuou no Trono depois da luta",
    "sem_bolsa": "a bolsa não abriu",
    "peca_nao_lida": "uma peça do herói não mostrou o detalhe",
    "sobrou_peca": "uma peça não saiu do corpo (a bolsa pode estar cheia)",
    "sem_equipar_melhores": "o botão Equipar melhores não apareceu",
    "sem_pergunta_melhores": "a pergunta do Equipar melhores não abriu",
    "peca_sumiu": "a peça não apareceu na bolsa",
    "peca_nao_vestiu": "o jogo não vestiu a peça",
    "nao_vestiu": "as peças não voltaram no meio da luta",
    "sem_estouro": "a vida do chefe não deu o passo esperado",
    "sobrou_vida": "sobrou vida depois dos golpes",
    "sem_slot": "o slot pedido não apareceu",
    "slot_vazio": "o slot pedido está vazio ou bloqueado",
    "slot_nao_trocou": "o jogo não trocou (a troca só vale na cidade inicial, Seul)",
    # A mina.
    "sem_phaser": NO_HOOK,
    "import_falhou": NO_HOOK,
    "sem_scenemanager": NO_HOOK,
    "sem_quadro": NO_HOOK,
    "sem_cena": NO_HOOK,
    "sem_net": NO_HOOK,
    "sem_gancho": NO_HOOK,
    "sem_mina": "a mina não está na tela",
    "sem_heroi": "o herói não apareceu na mina",
    "confirmacao_inesperada": "o jogo fez uma pergunta que o keeper não esperava, e ele cancelou",
    "sem_mineracao": "o botão da Mineração não apareceu",
    "sem_portais": "os portais da mina não apareceram",
    "portal_nao_trocou": "o painel da mina não trocou de portal",
    "sem_sala_da_faixa": "a sala da faixa do herói não apareceu na Praça",
    "sala_de_invasor": "só havia a sala de baixo, onde o herói entraria como invasor",
    "sem_bilhete_em_uso": "o portal não tem bilhete em uso",
    "bilhete_no_outro_portal": "há um bilhete em uso no outro portal",
    "tem_bilhete_comum": "ainda há bilhete comum do dia, e o dourado espera",
    "sem_bilhete_dourado": "a conta não tem bilhete dourado",
    "sem_compra": "o jogo não ofereceu a compra do dourado",
    "sem_preco": "o preço não apareceu na tela",
    "preco_mudou": "o preço do dourado passou do teto",
    "sem_diamante": "não há diamante para o dourado",
    "compra_sem_botao": "a confirmação da compra veio sem o botão",
    "compra_falhou": "a compra do dourado não entrou",
    "bilhete_errado": "o painel não marcou o bilhete escolhido",
    "sem_modo": "o botão do modo (Pacífico ou Hostil) não apareceu",
    "sem_resumo": "o resumo do fim do bilhete não apareceu",
    "sem_auto": "o botão do AUTO não apareceu",
    "fora_da_mina": "o herói não está na mina",
    "ainda_na_mina": "o herói continuou na mina",
    "fora_da_praca": "o herói não está na Praça",
    "sem_bag": "a bag não apareceu",
    "sem_bag_aberta": "a bag não abriu",
    "sem_pedrinha": "não há pedrinha na bag",
    "sem_pergunta": "a pergunta de quantas jogar fora não apareceu",
    "pergunta_estranha": "a pergunta do jogo era outra",
    "quantidade_nao_pegou": "a quantidade não entrou no campo",
    "sem_jogar_fora": "o botão de jogar fora não apareceu",
    "nao_caido": "o herói não estava caído",
    "sem_renascer": "o botão Renascer não apareceu",
    # As cartas.
    "sem_cartas": "o botão Cartas não apareceu",
    "sem_aba_sombras": "a aba Equipadas (era Sombras) do livro das cartas não abriu",
    "cartas_antigas": "o jogo abriu o painel antigo das cartas, que o keeper não lê mais",
    "cartas_fora": "o jogo avisou que as cartas estão sem conexão ou desligadas",
    "livro_estreito": "o livro das cartas abriu numa tela estreita demais para o keeper ler",
    "sem_filtro_time": "o filtro Time das sombras não apareceu no livro das cartas",
    "sem_lista_de_cartas": "a lista das cartas livres não apareceu no livro das cartas",
    "lista_incompleta": "as folhas do livro das cartas não viraram até o fim",
    "fusao_pendente": "o jogo ainda não conferiu uma fusão em que a conexão caiu",
    "altar_preso": "o altar da Fusão não ficou limpo",
    "sem_aba_fusao": "a aba Fusão do painel das cartas não abriu",
    "sem_aba_album": "a aba Álbum do painel das cartas não abriu",
    "sem_principal": "a carta principal não estava entre as livres",
    "principal": "o altar não ficou com a carta principal pedida",
    "material_preso": "o altar não soltou os materiais que o jogo preencheu",
    "sem_material": "o material escolhido não estava entre os aceitos pelo altar",
    "material_recusado": "o altar não aceitou o material escolhido",
    "altar_diferente": "o altar ficou diferente do pedido, e o keeper não fundiu",
    "sem_fundir": "o botão Fundir não estava disponível",
    "sem_resultado": "o resultado da fusão não apareceu (o painel mostra na próxima olhada)",
    "sem_sombra": "a sombra não apareceu no painel",
    "sem_remover": "o botão Remover da sombra não apareceu",
    "nao_saiu": "a carta não saiu da sombra",
    "ocupada": "a sombra já tinha carta",
    "sem_carta": "não há carta livre dessa espécie para a sombra",
    "sem_folha": "a lista de cartas da sombra não abriu",
    "sem_essa_carta": "a carta pedida não estava na lista da sombra",
    "nao_entrou": "a carta não entrou na sombra",
    # O mercado (e o filtro, que é também o do livro das cartas).
    "filtro_preso": "um filtro da tela ficou ligado, e o keeper não conseguiu tirar",
    "sem_mercado": "o mercado não abriu",
    "sem_correio": "o correio não abriu",
    "correio_lento": "o correio demorou a responder",
    "preso": "a carta não saiu (bolsa cheia ou carta presa)",
    "sem_item": "o item não apareceu na tela",
    "sem_item_menu": "o item do menu não apareceu",
    "sem_formulario": "o formulário não abriu",
    "sem_campos": "os campos do formulário não apareceram",
    "cotacao": "o câmbio na tela era outro",
    "preco_quebrado": "o total não dá um preço inteiro por diamante, e o jogo só aceita assim",
    "confirmacao_diferente": "o jogo pediu para confirmar outra coisa, e o keeper não confirmou",
    "recusado": "o jogo recusou",
    "sem_anunciar": "o botão Anunciar não estava disponível",
    "nao_achei": "o anúncio não estava na lista",
    "ambigua": "havia mais de um anúncio igual, e o keeper não escolheu",
    "ambiguo": "havia mais de um item igual, e o keeper não escolheu",
    "pilha_menor": "a pilha do item na mochila é pequena demais para o anúncio",
    "sem_cancelar": "o botão Cancelar não apareceu",
    "sem_trocar": "o botão Trocar não estava disponível",
    "sem_busca": "a busca não apareceu",
    "sem_detalhe": "o anúncio não abriu (alguém pode ter comprado antes)",
    "outro_vendedor": "o anúncio já era de outro vendedor",
    "sem_quantidade": "o campo de quantidade não apareceu",
    "menos_disponivel": "havia menos itens à venda do que o pedido",
    "total": "o total na tela não bateu com a conta",
    "sem_comprar": "o botão Comprar não estava disponível",
    "sem_resposta": "o jogo não respondeu à compra",
    "sem_meus_pedidos": "a lista Meus pedidos não apareceu",
    "pedidos_sem_resposta": "o jogo não mandou a lista de pedidos",
    "nivel": "o jogo pediu o nível ou a raridade do item, e o keeper não escolheu",
    "duracao": "a duração de 2 dias não apareceu",
    "sem_modal": "a janela de confirmação não abriu",
    "sem_moeda": "a moeda não apareceu na lista",
    "resumo": "o resumo na tela não bateu com o pedido",
    "sem_confirmar": "o botão Confirmar não estava disponível",
    "sem_novo_pedido": "o botão Novo pedido não apareceu",
    "quantidade": "a quantidade na tela era outra",
    "sem_publicar": "o botão Publicar não estava disponível",
    "outro_pedido": "a confirmação era de outro pedido",
    # Exceções da tela (o nome da classe).
    "TimeoutError": "a tela do jogo demorou demais para responder",
    "Error": "o navegador do jogo fechou ou recarregou no meio",
    "TargetClosedError": "o navegador do jogo fechou no meio",
}


# Códigos cujo `detail` é texto do jogo que ajuda quem lê (o resto fica só no log).
SHOW_DETAIL = frozenset(
    {"entrar_desligado", "sala_de_invasor", "menos_disponivel", "modal", "janela", "total",
     "resumo", "quantidade", "pilha_menor", "nao_achei", "preso", "sem_anunciar", "sem_trocar",
     "recusado",
     "pedidos_sem_resposta", "sem_novo_pedido", "confirmacao_diferente", "confirmacao_inesperada",
     "correio_lento", "filtro_preso"}
)  # fmt: skip


def say(code: str, detail: str = "") -> str:
    """A frase do código, com o texto do jogo entre parênteses quando ele ajuda."""
    text = explain(code)
    shown = detail.strip()[:120] if code in SHOW_DETAIL else ""
    return f"{text} ({shown})" if shown else text


def explain(code: str) -> str:
    """A frase do código; códigos com parte variável (`sem_bilhete_azul`, `sem_portal_vermelho`,
    `estado_locked`) também. Vazio: "sem motivo"."""
    code = (code or "").strip()
    if not code:
        return "sem motivo"
    text = TEXTS.get(code)
    if text is not None:
        return text
    for prefix, sentence in (
        ("sem_bilhete_", "o jogo não tem bilhete {}"),
        ("sem_portal_", "o portal {} não apareceu"),
    ):
        rest = code.removeprefix(prefix)
        if rest != code and rest in PORTALS:
            return sentence.format(PORTALS[rest])
    if code.startswith("estado_"):
        return "o destino não está liberado no jogo"
    if code.startswith("mercado: "):
        return "o mercado: " + explain(code.removeprefix("mercado: "))
    return f"a tela do jogo não respondeu como o keeper esperava ({code})"


def known(code: str) -> bool:
    """O código tem frase própria (o teste confere os que os scripts devolvem)."""
    return not explain(code).startswith("a tela do jogo não respondeu como o keeper esperava")
