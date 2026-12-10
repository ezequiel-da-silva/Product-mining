import os
import sys

import pytest
from pydantic import ValidationError

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from schemas import (
    NICHOS_CANONICOS,
    AnaliseAnuncioSchema,
    GeracaoAnguloSchema,
    nicho_canonico,
    nivel_risco_de,
    schema_geracao_angulo,
)


def test_analise_schema_sucesso():
    dados_mock = {
        "transcricao_video": "Compre agora este produto fantástico.",
        "gancho_3s": "Explosão na tela.",
        "nicho": "Utilidades",
        "gatilho_mental": "Urgência",
        "tipo_angulo": "demonstracao",
        "objecoes_quebradas": ["É caro", "Demora"],
        "preco_oferta_estimado": 199.90,
        "preco_moeda": "brl",
        "margem_estimada_pct": 50,
        "termos_busca": ["suporte monitor"],
        "angulos_alternativos": [
            {
                "titulo": "Praticidade",
                "foco_emocional": "Economia de tempo",
                "copy_sugerida": "Poupe 3 horas do seu dia.",
            }
        ],
    }
    esquema = AnaliseAnuncioSchema(**dados_mock)
    assert "angulos_alternativos" not in AnaliseAnuncioSchema.model_fields
    assert esquema.nicho == "Utilidades"
    assert esquema.sub_nicho is None
    assert esquema.preco_oferta_estimado == 199.90
    assert esquema.preco_moeda == "BRL"
    assert esquema.tipo_angulo == "demonstracao"
    assert esquema.nivel_risco == "baixo"
    assert esquema.alertas_risco == []


def test_analise_schema_rejeita_nicho_livre():
    dados = {
        "transcricao_video": "Compre agora.",
        "gancho_3s": "Produto na mão.",
        "nicho": "Pet Shop",
        "gatilho_mental": "Urgência",
        "tipo_angulo": "demonstracao",
        "objecoes_quebradas": [],
        "termos_busca": ["suporte monitor"],
        "angulos_alternativos": [],
    }
    with pytest.raises(ValidationError):
        AnaliseAnuncioSchema(**dados)


def test_analise_schema_outros_exige_sub_nicho():
    dados = {
        "transcricao_video": "Compre agora.",
        "gancho_3s": "Produto na mão.",
        "nicho": "Outros",
        "gatilho_mental": "Urgência",
        "tipo_angulo": "dor_problema",
        "objecoes_quebradas": [],
        "termos_busca": ["suporte monitor"],
        "angulos_alternativos": [],
    }
    with pytest.raises(ValidationError):
        AnaliseAnuncioSchema(**dados)

    esquema = AnaliseAnuncioSchema(**dados, sub_nicho="  Pet Shop  ")
    assert esquema.nicho == "Outros"
    assert esquema.sub_nicho == "Pet Shop"


def test_nicho_canonico_ignora_caixa_e_acento():
    assert nicho_canonico("  PET ") == "Pet"
    assert nicho_canonico("saude e beleza") == "Saúde e Beleza"
    assert nicho_canonico("pet shop") is None
    assert nicho_canonico("") is None
    assert "Outros" in NICHOS_CANONICOS


def test_analise_schema_descarta_preco_ambiguo():
    dados = {
        "transcricao_video": "Custa cento e noventa.",
        "gancho_3s": "Produto na mão.",
        "nicho": "Casa",
        "gatilho_mental": "Preço",
        "tipo_angulo": "comparativo",
        "objecoes_quebradas": [],
        "preco_oferta_estimado": 199.90,
        "termos_busca": ["  suporte   monitor  "],
        "angulos_alternativos": [],
    }
    sem_moeda = AnaliseAnuncioSchema(**dados)
    assert sem_moeda.termos_busca == ["suporte monitor"]
    assert sem_moeda.preco_oferta_estimado is None
    assert sem_moeda.preco_moeda is None

    euro = AnaliseAnuncioSchema(**dados, preco_moeda="EUR")
    assert euro.preco_oferta_estimado is None
    assert euro.preco_moeda is None


def test_geracao_de_angulo_aceita_um_e_rejeita_dois():
    um = {
        "angulos_alternativos": [
            {"tipo": "dor_problema", "titulo": "Um", "foco_emocional": "Medo", "copy_sugerida": "Copy 1"},
        ]
    }
    dois = {
        "angulos_alternativos": [
            {"tipo": "dor_problema", "titulo": "Um", "foco_emocional": "Medo", "copy_sugerida": "Copy 1"},
            {"tipo": "demonstracao", "titulo": "Dois", "foco_emocional": "Vaidade", "copy_sugerida": "Copy 2"},
        ]
    }

    assert len(GeracaoAnguloSchema(**um).angulos_alternativos) == 1
    with pytest.raises(ValidationError):
        GeracaoAnguloSchema(**dois)
    with pytest.raises(ValidationError):
        GeracaoAnguloSchema(angulos_alternativos=[])


def test_angulo_oposto_rejeita_o_arquétipo_original():
    esquema = schema_geracao_angulo("demonstracao")
    with pytest.raises(ValidationError):
        esquema(
            angulos_alternativos=[
                {
                    "tipo": "demonstracao",
                    "titulo": "Igual",
                    "foco_emocional": "Uso",
                    "copy_sugerida": "Veja funcionar.",
                }
            ]
        )
    gerado = esquema(
        angulos_alternativos=[
            {
                "tipo": "dor_problema",
                "titulo": "Oposto",
                "foco_emocional": "Dor",
                "copy_sugerida": "Cansou do jeito antigo.",
            }
        ]
    )
    assert gerado.angulos_alternativos[0].tipo == "dor_problema"
    assert schema_geracao_angulo(None) is GeracaoAnguloSchema


def test_analise_rejeita_arquétipo_desconhecido():
    dados = {
        "transcricao_video": "Teste",
        "gancho_3s": "Gancho",
        "nicho": "Casa",
        "gatilho_mental": "Urgência",
        "tipo_angulo": "oferta",
        "termos_busca": ["suporte monitor"],
        "objecoes_quebradas": [],
    }
    with pytest.raises(ValidationError):
        AnaliseAnuncioSchema(**dados)


def test_analise_schema_falha_campo_obrigatorio():
    with pytest.raises(ValidationError):
        AnaliseAnuncioSchema(**{"nicho": "Casa"})


def test_termos_busca_rejeita_url_e_mais_de_dois():
    base = {
        "transcricao_video": "Teste",
        "gancho_3s": "Gancho",
        "nicho": "Casa",
        "gatilho_mental": "Urgência",
        "tipo_angulo": "demonstracao",
        "objecoes_quebradas": [],
    }
    with pytest.raises(ValidationError):
        AnaliseAnuncioSchema(**base, termos_busca=["https://loja.example/p"])
    with pytest.raises(ValidationError):
        AnaliseAnuncioSchema(**base, termos_busca=["um", "dois", "tres"])
    with pytest.raises(ValidationError):
        AnaliseAnuncioSchema(**base, termos_busca=[])
    curto = AnaliseAnuncioSchema(**base, termos_busca=["ab"])
    assert curto.termos_busca == ["ab"]


def _base_analise(**extra):
    dados = {
        "transcricao_video": "Teste",
        "gancho_3s": "Gancho",
        "nicho": "Casa",
        "gatilho_mental": "Urgência",
        "tipo_angulo": "demonstracao",
        "objecoes_quebradas": [],
        "termos_busca": ["suporte monitor"],
    }
    dados.update(extra)
    return dados


def test_risco_recalcula_nivel_a_partir_dos_alertas():
    vazio = AnaliseAnuncioSchema(**_base_analise(nivel_risco="alto", alertas_risco=[]))
    assert vazio.nivel_risco == "baixo"
    medio = AnaliseAnuncioSchema(
        **_base_analise(
            nivel_risco="baixo",
            alertas_risco=[{"tipo": "garantia_sem_lastro", "trecho_ou_motivo": "Promete garantia vitalícia"}],
        )
    )
    assert medio.nivel_risco == "medio"
    alto = AnaliseAnuncioSchema(
        **_base_analise(
            nivel_risco="baixo",
            alertas_risco=[
                {"tipo": "regulatorio", "trecho_ou_motivo": "Carregador veicular exige Inmetro"},
                {"tipo": "garantia_sem_lastro", "trecho_ou_motivo": "Indestrutível"},
            ],
        )
    )
    assert alto.nivel_risco == "alto"
    assert nivel_risco_de(alto.alertas_risco) == "alto"


def test_risco_rejeita_tipo_e_trecho_invalidos():
    with pytest.raises(ValidationError):
        AnaliseAnuncioSchema(
            **_base_analise(alertas_risco=[{"tipo": "outro", "trecho_ou_motivo": "motivo"}])
        )
    with pytest.raises(ValidationError):
        AnaliseAnuncioSchema(
            **_base_analise(
                alertas_risco=[
                    {
                        "tipo": "alegacao_saude",
                        "trecho_ou_motivo": "um dois tres quatro cinco seis sete oito nove dez onze doze treze",
                    }
                ]
            )
        )
    marca = AnaliseAnuncioSchema(
        **_base_analise(
            alertas_risco=[{"tipo": "marca_copia", "trecho_ou_motivo": "  Emblema BMW  na  capa  "}]
        )
    )
    assert marca.nivel_risco == "alto"
    assert marca.alertas_risco[0].trecho_ou_motivo == "Emblema BMW na capa"


def test_analise_schema_margem_invalida():
    dados_base = {
        "transcricao_video": "Teste",
        "gancho_3s": "Gancho",
        "nicho": "Casa",
        "gatilho_mental": "Escassez",
        "tipo_angulo": "demonstracao",
        "termos_busca": ["suporte monitor"],
        "objecoes_quebradas": [],
        "angulos_alternativos": [],
    }
    # Margem acima de 100 deve falhar
    with pytest.raises(ValidationError):
        AnaliseAnuncioSchema(**dados_base, margem_estimada_pct=150)

    # Margem negativa deve falhar
    with pytest.raises(ValidationError):
        AnaliseAnuncioSchema(**dados_base, margem_estimada_pct=-10)
