import csv
import json
import os
import re
import sys
from typing import List, Dict

import requests


def listar_imagens_png(pasta_digitalizados: str) -> List[str]:
    """
    Lista todas as imagens PNG na pasta Digitalizados, com caminho completo.
    """
    if not os.path.isdir(pasta_digitalizados):
        return []

    arquivos = [
        os.path.join(pasta_digitalizados, nome)
        for nome in os.listdir(pasta_digitalizados)
        if nome.lower().endswith(".png")
    ]

    arquivos.sort()
    return arquivos


def limpar_result_text(texto: str) -> str:
    """
    Remove delimitadores de bloco de código (```), se existirem,
    preservando as quebras de linha internas.
    """
    texto = texto.strip()

    # Remove crases triplas no início e fim, se existirem
    if texto.startswith("```") and texto.endswith("```"):
        texto = texto[3:-3].strip()

    return texto


def extrair_linhas_tabela(texto_ocr: str) -> List[Dict[str, str]]:
    """
    Extrai apenas as linhas que seguem o formato da tabela:
    Lote, Ori., Data, Histórico, Doc, Lançamento, Saldo.
    """
    linhas = texto_ocr.splitlines()

    # Valores monetários no formato brasileiro, com possível sinal negativo no fim
    padrao_valor = re.compile(r"^\d{1,3}(?:\.\d{3})*,\d{2}-?$")

    registros: List[Dict[str, str]] = []

    for linha in linhas:
        linha = linha.strip()
        if not linha:
            continue

        partes = linha.split()
        if len(partes) < 4:
            # Muito curta para conter todos os campos
            continue

        # Primeiro campo: lote (apenas digitos, mas pode vir com sufixo, ex: "5044*")
        m_lote = re.match(r"^(\d+)", partes[0])
        # Segundo campo: origem (apenas digitos, mas pode vir com sufixo, ex: "5044*")
        m_origem = re.match(r"^(\d+)", partes[1])
        data_bruta = partes[2]

        if not (m_lote and m_origem):
            # Se nao conseguirmos extrair ao menos os digitos iniciais de lote/origem, ignora
            continue

        lote = m_lote.group(1)
        origem = m_origem.group(1)

        # Data: aceita "dd/mm/aa" possivelmente com caracteres extras no fim (ex: "15/10/22*")
        m_data = re.match(r"^(\d{2}/\d{2}/\d{2})", data_bruta)
        if not m_data:
            continue

        data = m_data.group(1)
        restante = partes[3:]

        # Descobre, a partir do final, 1 ou 2 valores monetarios (lancamento e saldo)
        valores: list[str] = []
        indice = len(restante) - 1

        while indice >= 0 and len(valores) < 2:
            if padrao_valor.match(restante[indice]):
                valores.insert(0, restante[indice])
                indice -= 1
            else:
                break

        # Tudo antes dos valores eh historico + possivel documento
        historico_tokens = restante[: indice + 1] if indice >= 0 else []
        documento = ""

        if historico_tokens:
            ultimo = historico_tokens[-1]
            if ultimo.isdigit():
                documento = ultimo
                historico_tokens = historico_tokens[:-1]

        historico = " ".join(historico_tokens).strip()

        lancamento = valores[0] if len(valores) >= 1 else ""
        saldo = valores[1] if len(valores) >= 2 else ""

        registros.append({
            "lote": lote,
            "origem": origem,
            "data": data,
            "historico": historico,
            "documento": documento,
            "lancamento": lancamento,
            "saldo": saldo,
        })

    return registros


def chamar_api_ocr_com_retentativas(caminho_imagem: str, tentativas: int = 3) -> str:
    """
    Chama a API de OCR com retentativas.

    Em caso de falha (erro de rede, status HTTP != 200, JSON invalido ou
    ausencia do campo result_text), tenta novamente ate o limite de tentativas.
    Lanca uma excecao se nao conseguir obter o texto apos todas as tentativas.
    """
    url_ocr = "http://195.35.40.169:8080/ocr/"
    nome_arquivo = os.path.basename(caminho_imagem)

    for tentativa in range(1, tentativas + 1):
        print(f"Tentativa {tentativa}/{tentativas} para imagem: {nome_arquivo}")
        try:
            with open(caminho_imagem, "rb") as f:
                arquivos = {"file": (nome_arquivo, f, "image/png")}
                resposta = requests.post(url_ocr, files=arquivos, timeout=120)
        except Exception as exc:
            erro = f"Erro de requisicao na tentativa {tentativa} para '{nome_arquivo}': {exc}"
            print(erro)
            if tentativa == tentativas:
                raise RuntimeError(erro)
            continue

        if resposta.status_code != 200:
            erro = (
                f"Status HTTP inesperado ({resposta.status_code}) "
                f"na tentativa {tentativa} para '{nome_arquivo}'."
            )
            print(erro)
            if tentativa == tentativas:
                raise RuntimeError(erro)
            continue

        try:
            dados = resposta.json()
        except json.JSONDecodeError:
            erro = (
                f"JSON invalido retornado pela API na tentativa {tentativa} "
                f"para '{nome_arquivo}'."
            )
            print(erro)
            if tentativa == tentativas:
                raise RuntimeError(erro)
            continue

        if "result_text" not in dados:
            erro = (
                f"Campo 'result_text' ausente no JSON na tentativa {tentativa} "
                f"para '{nome_arquivo}'."
            )
            print(erro)
            if tentativa == tentativas:
                raise RuntimeError(erro)
            continue

        texto_ocr = limpar_result_text(str(dados["result_text"]))
        return texto_ocr

    # Nao deveria chegar aqui por causa dos raises acima
    raise RuntimeError(f"Falha desconhecida ao processar '{nome_arquivo}'.")


def main() -> None:
    """
    Envia todas as imagens PNG da pasta Digitalizados para a API de OCR
    e grava/atualiza um unico CSV com os dados dos lancamentos.

    Em caso de falha na chamada da API para uma imagem, tenta pelo menos
    3 vezes antes de registrar a falha no relatorio final.
    """
    # Descobre o diretório onde o script está
    base_dir = os.path.dirname(os.path.abspath(__file__))
    pasta_digitalizados = os.path.join(base_dir, "Digitalizados")
    arquivo_saida_csv = os.path.join(base_dir, "resultado_ocr_teste.csv")

    if not os.path.isdir(pasta_digitalizados):
        print("Pasta 'Digitalizados' nao encontrada ao lado do script.")
        sys.exit(1)

    imagens = listar_imagens_png(pasta_digitalizados)

    if not imagens:
        print("Nenhuma imagem PNG encontrada na pasta 'Digitalizados'.")
        sys.exit(1)

    falhas: List[str] = []
    total_registros = 0

    # Abre o CSV uma unica vez e escreve o cabecalho
    try:
        with open(arquivo_saida_csv, "w", encoding="utf-8-sig", newline="") as csv_out:
            escritor = csv.writer(csv_out, delimiter=";")
            escritor.writerow(
                [
                    "lote",
                    "origem",
                    "data",
                    "historico",
                    "documento",
                    "lancamento",
                    "saldo",
                ]
            )

            for idx, caminho_imagem in enumerate(imagens, start=1):
                nome_arquivo = os.path.basename(caminho_imagem)
                print(f"\nProcessando imagem {idx}/{len(imagens)}: {nome_arquivo}")

                try:
                    texto_ocr = chamar_api_ocr_com_retentativas(caminho_imagem)
                except Exception as exc:
                    mensagem = (
                        f"Falha ao processar '{nome_arquivo}' apos 3 tentativas: {exc}"
                    )
                    print(mensagem)
                    falhas.append(mensagem)
                    continue

                registros = extrair_linhas_tabela(texto_ocr)

                if not registros:
                    mensagem = (
                        f"Nenhum lancamento reconhecido na imagem '{nome_arquivo}'."
                    )
                    print(mensagem)
                    falhas.append(mensagem)
                    continue

                for reg in registros:
                    escritor.writerow(
                        [
                            reg["lote"],
                            reg["origem"],
                            reg["data"],
                            reg["historico"],
                            reg["documento"],
                            reg["lancamento"],
                            reg["saldo"],
                        ]
                    )
                    total_registros += 1
    except Exception as exc:
        print(f"Erro ao gravar o arquivo CSV '{arquivo_saida_csv}': {exc}")
        sys.exit(1)

    print(f"\nProcessamento concluido. Registros gravados: {total_registros}")
    print(f"Arquivo CSV gerado/atualizado em: {arquivo_saida_csv}")

    if falhas:
        print("\nRelatorio de falhas:")
        for item in falhas:
            print(f"- {item}")
    else:
        print("\nNao houve falhas no processamento das imagens.")


if __name__ == "__main__":
    main()


