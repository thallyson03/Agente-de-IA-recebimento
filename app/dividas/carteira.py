"""Carteira de clientes a cobrar, importada da planilha do sistema de crédito."""
from __future__ import annotations

import csv
import io
import logging
import re
import zipfile
from datetime import date, datetime, timedelta
from xml.etree import ElementTree as ET

from sqlalchemy import delete, func, select

from app import db

log = logging.getLogger("carteira")

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
EXCEL_EPOCH = date(1899, 12, 30)

ALIASES = {
    "cpf": ("cpf", "cnpjcpf", "documento"),
    "nome": ("nomecliente", "nome", "cliente"),
    "telefone": ("contatocliente", "telefone", "celular", "fone", "whatsapp"),
    "contrato": ("credito", "contrato", "contratooriginal", "proposta"),
    "descricao": ("nomeproduto", "produto", "descricao"),
    "valor_original": ("valorautorizado", "valororiginal", "valor"),
    "valor_atualizado": ("saldogeral", "saldototal", "saldo", "valoratualizado", "valordaparcela"),
    "dias_atraso": ("atraso", "diasematraso", "diasatraso"),
    "vencimento": ("venctomaisatrasado", "ultimovencimento", "vencimento", "vencimentooriginal"),
}


def so_digitos(valor: str | None) -> str:
    return "".join(ch for ch in str(valor or "") if ch.isdigit())


def normalizar_cpf(valor: str | None) -> str:
    texto = str(valor or "").strip()
    if re.fullmatch(r"\d+\.0+", texto):
        texto = texto.split(".", 1)[0]
    digitos = so_digitos(texto)
    if not digitos:
        return ""
    return digitos.zfill(11)[-11:]


def normalizar_telefone(valor: str | None) -> str:
    digitos = so_digitos(valor)
    if digitos.startswith("55") and len(digitos) >= 12:
        digitos = digitos[2:]
    if len(digitos) >= 11:
        return digitos[-11:]
    if len(digitos) >= 10:
        return digitos[-10:]
    return digitos


def chave_telefone(valor: str | None) -> str:
    """DDD + os 8 últimos dígitos, para o nono dígito não impedir o vínculo."""
    digitos = normalizar_telefone(valor)
    if len(digitos) >= 10:
        return digitos[:2] + digitos[-8:]
    return digitos


def mascarar_telefone(valor: str | None) -> str:
    digitos = normalizar_telefone(valor)
    if len(digitos) < 6:
        return "*" * len(digitos)
    return digitos[:2] + "*" * (len(digitos) - 6) + digitos[-4:]


def _chave(nome: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (nome or "").strip().lower())


def _numero(valor) -> float:
    if valor is None or valor == "":
        return 0.0
    if isinstance(valor, (int, float)):
        return float(valor)
    texto = str(valor).strip().replace("R$", "").replace(" ", "")
    if "," in texto and "." in texto:
        texto = texto.replace(".", "").replace(",", ".")
    elif "," in texto:
        texto = texto.replace(",", ".")
    return float(texto)


def _inteiro(valor) -> int:
    return int(round(_numero(valor)))


def _data(valor) -> str:
    if valor is None or valor == "":
        return ""
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    texto = str(valor).strip()
    if re.fullmatch(r"\d+(\.0+)?", texto):
        serial = int(float(texto))
        if 20000 <= serial <= 80000:
            return (EXCEL_EPOCH + timedelta(days=serial)).isoformat()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(texto[:10], fmt).date().isoformat()
        except ValueError:
            continue
    return texto[:10]


def _mapa_colunas(cabecalho: list[str]) -> dict[str, int]:
    indices = {_chave(nome): i for i, nome in enumerate(cabecalho)}
    mapa = {}
    for campo, nomes in ALIASES.items():
        for nome in nomes:
            if nome in indices:
                mapa[campo] = indices[nome]
                break
    return mapa


def _celula(linha: list, mapa: dict[str, int], campo: str):
    i = mapa.get(campo)
    if i is None or i >= len(linha):
        return ""
    return linha[i]


def linhas_para_registros(linhas: list[list]) -> list[dict]:
    if not linhas:
        return []
    cabecalho = [str(c or "") for c in linhas[0]]
    mapa = _mapa_colunas(cabecalho)
    if "cpf" not in mapa or "contrato" not in mapa:
        raise ValueError("a planilha precisa das colunas Cpf e Credito (ou Contrato)")
    saida = []
    for bruta in linhas[1:]:
        if not any(str(c or "").strip() for c in bruta):
            continue
        cpf = normalizar_cpf(_celula(bruta, mapa, "cpf"))
        contrato = str(_celula(bruta, mapa, "contrato") or "").strip()
        if not cpf or not contrato:
            continue
        atualizado = _numero(_celula(bruta, mapa, "valor_atualizado"))
        original = _numero(_celula(bruta, mapa, "valor_original")) or atualizado
        saida.append({
            "cpf": cpf,
            "nome": str(_celula(bruta, mapa, "nome") or "").strip(),
            "telefone": normalizar_telefone(_celula(bruta, mapa, "telefone")),
            "contrato": contrato,
            "descricao": str(_celula(bruta, mapa, "descricao") or "").strip() or "Contrato em atraso",
            "valor_original": original,
            "valor_atualizado": atualizado or original,
            "dias_atraso": _inteiro(_celula(bruta, mapa, "dias_atraso")),
            "vencimento_original": _data(_celula(bruta, mapa, "vencimento")),
        })
    return saida


def _texto_celula(celula: ET.Element, strings: list[str]) -> str:
    tipo = celula.get("t")
    if tipo == "s":
        v = celula.find("m:v", NS)
        if v is None or v.text is None:
            return ""
        return strings[int(v.text)]
    if tipo == "inlineStr":
        return "".join(celula.itertext()).strip()
    v = celula.find("m:v", NS)
    return "" if v is None or v.text is None else v.text


def _coluna(ref: str) -> int:
    letras = "".join(ch for ch in ref if ch.isalpha())
    n = 0
    for ch in letras:
        n = n * 26 + (ord(ch.upper()) - 64)
    return n - 1


def ler_xlsx(conteudo: bytes) -> list[list]:
    with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
        strings: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            raiz = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in raiz.findall("m:si", NS):
                strings.append("".join(si.itertext()))
        sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        linhas = []
        for row in sheet.findall("m:sheetData/m:row", NS):
            valores: dict[int, str] = {}
            maior = -1
            for celula in row.findall("m:c", NS):
                ref = celula.get("r") or ""
                idx = _coluna(ref) if ref else maior + 1
                valores[idx] = _texto_celula(celula, strings)
                maior = max(maior, idx)
            linhas.append([valores.get(i, "") for i in range(maior + 1)])
        return linhas


def ler_csv(conteudo: bytes) -> list[list]:
    texto = conteudo.decode("utf-8-sig")
    amostra = texto[:2048]
    dialect = csv.Sniffer().sniff(amostra, delimiters=";,\t")
    return [list(row) for row in csv.reader(io.StringIO(texto), dialect)]


def ler_arquivo(nome: str, conteudo: bytes) -> list[dict]:
    baixo = (nome or "").lower()
    try:
        if baixo.endswith(".csv"):
            linhas = ler_csv(conteudo)
        else:
            linhas = ler_xlsx(conteudo)
    except (zipfile.BadZipFile, ET.ParseError, UnicodeDecodeError, csv.Error) as e:
        raise ValueError("não foi possível ler a planilha") from e
    return linhas_para_registros(linhas)


def _registro_limpo(reg: dict) -> dict:
    cpf = normalizar_cpf(reg.get("cpf"))
    contrato = str(reg.get("contrato") or "").strip()
    if not cpf or not contrato:
        raise ValueError("cada cliente precisa de cpf e contrato")
    atualizado = _numero(reg.get("valor_atualizado"))
    original = _numero(reg.get("valor_original")) or atualizado
    return {
        "cpf": cpf,
        "nome": str(reg.get("nome") or "").strip(),
        "telefone": normalizar_telefone(reg.get("telefone")),
        "contrato": contrato,
        "descricao": str(reg.get("descricao") or "").strip() or "Contrato em atraso",
        "valor_original": original,
        "valor_atualizado": atualizado or original,
        "dias_atraso": _inteiro(reg.get("dias_atraso")),
        "vencimento_original": _data(reg.get("vencimento_original") or reg.get("vencimento")),
    }


def importar_registros(registros: list[dict]) -> dict:
    registros = [_registro_limpo(r) for r in registros]
    if not registros:
        raise ValueError("nenhum cliente válido na base")
    cpfs = set()
    with db.Sessao() as s:
        for reg in registros:
            cpfs.add(reg["cpf"])
            atual = s.get(db.ClienteCarteira, reg["cpf"]) or db.ClienteCarteira(cpf=reg["cpf"])
            atual.nome = reg["nome"] or atual.nome
            atual.telefone = reg["telefone"] or atual.telefone
            atual.atualizado_em = db.agora()
            s.merge(atual)
        s.execute(delete(db.DividaCarteira).where(db.DividaCarteira.cpf.in_(cpfs)))
        for reg in registros:
            s.add(db.DividaCarteira(
                cpf=reg["cpf"],
                contrato=reg["contrato"],
                descricao=reg["descricao"],
                valor_original=reg["valor_original"],
                valor_atualizado=reg["valor_atualizado"],
                dias_atraso=reg["dias_atraso"],
                vencimento_original=reg["vencimento_original"],
                atualizado_em=db.agora(),
            ))
        s.commit()
        clientes = s.scalar(select(func.count()).select_from(db.ClienteCarteira)) or 0
        dividas = s.scalar(select(func.count()).select_from(db.DividaCarteira)) or 0
    return {"ok": True, "importados": len(registros), **resumo()}


def resumo() -> dict:
    with db.Sessao() as s:
        clientes = s.scalar(select(func.count()).select_from(db.ClienteCarteira)) or 0
        dividas = s.scalar(select(func.count()).select_from(db.DividaCarteira)) or 0
        vinculados = s.scalar(select(func.count()).select_from(db.ClienteCarteira).where(
            db.ClienteCarteira.lead_id.is_not(None))) or 0
    return {"clientes": clientes, "dividas": dividas, "vinculados": vinculados}


def carteira_ativa() -> bool:
    with db.Sessao() as s:
        return (s.scalar(select(func.count()).select_from(db.ClienteCarteira)) or 0) > 0


def cliente_por_lead(lead_id: int) -> db.ClienteCarteira | None:
    with db.Sessao() as s:
        return s.scalar(select(db.ClienteCarteira).where(db.ClienteCarteira.lead_id == lead_id))


def vincular_por_telefones(lead_id: int, telefones: list[str]) -> db.ClienteCarteira | None:
    alvos = {chave_telefone(t) for t in telefones if chave_telefone(t)}
    mascarados = [mascarar_telefone(t) for t in telefones if mascarar_telefone(t)]
    if not alvos:
        log.warning("lead %s: contato da Kommo sem telefone para cruzar com a carteira", lead_id)
        return None
    with db.Sessao() as s:
        ja = s.scalar(select(db.ClienteCarteira).where(db.ClienteCarteira.lead_id == lead_id))
        if ja:
            return ja
        clientes = list(s.scalars(select(db.ClienteCarteira)).all())
        achados = [
            c for c in clientes
            if c.telefone and chave_telefone(c.telefone) in alvos
        ]
        if len(achados) != 1:
            finais = {chave[-8:] for chave in alvos if len(chave) >= 8}
            parecidos = [
                mascarar_telefone(c.telefone)
                for c in clientes
                if c.telefone and (
                    chave_telefone(c.telefone)[:2] in {chave[:2] for chave in alvos}
                    or c.telefone[-8:] in finais
                )
            ]
            log.warning(
                "lead %s: telefone da Kommo %s não vinculou (%s candidato(s)); carteira parecida %s",
                lead_id,
                mascarados or ["(vazio)"],
                len(achados),
                parecidos or ["(nenhum)"],
            )
            return None
        cliente = achados[0]
        cliente.lead_id = lead_id
        cliente.atualizado_em = db.agora()
        s.commit()
        s.refresh(cliente)
        log.info(
            "lead %s: vinculado à carteira pelo telefone %s",
            lead_id,
            mascarar_telefone(cliente.telefone),
        )
        return cliente


def dividas_do_cpf(cpf: str) -> list[db.DividaCarteira]:
    with db.Sessao() as s:
        return list(s.scalars(select(db.DividaCarteira).where(db.DividaCarteira.cpf == cpf)).all())
