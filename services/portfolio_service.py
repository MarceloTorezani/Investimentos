from decimal import Decimal
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from config.database import get_session
from database.investment_models import Ativo, Operacao
from services.corporate_action_math import apply_corporate_action, ordered_history
from services.corporate_action_service import list_corporate_actions
from services.quote_service import get_current_quotes
from services.cash_service import cash_balances

ZERO = Decimal("0")


def _d(value) -> Decimal:
    return Decimal(str(value)) if value is not None else ZERO


def _asset_type_label(tipo: str) -> str:
    return {
        "ACAO": "Ação Nacional",
        "FII": "Fundo Imobiliário (FII)",
        "STOCK": "Stock Americana",
        "ETF": "ETF Internacional",
        "BDR": "BDR",
    }.get(tipo, tipo)


def calculate_portfolio(usuario_id: int) -> dict:
    with get_session() as db:
        operations = db.scalars(
            select(Operacao)
            .options(joinedload(Operacao.ativo))
            .where(Operacao.usuario_id == usuario_id)
            .order_by(Operacao.data_operacao.asc(), Operacao.id.asc())
        ).all()

    asset_ids = sorted({int(op.ativo_id) for op in operations})
    corporate_actions = list_corporate_actions(asset_ids)
    actions_by_asset: dict[int, list] = {}
    for action in corporate_actions:
        actions_by_asset.setdefault(int(action.ativo_id), []).append(action)

    states: dict[int, dict] = {}
    operations_by_asset: dict[int, list] = {}
    for op in operations:
        operations_by_asset.setdefault(int(op.ativo_id), []).append(op)

    for asset_id, asset_operations in operations_by_asset.items():
        first_op = asset_operations[0]
        ativo = first_op.ativo
        state = {
            "ativo_id": asset_id,
            "codigo": ativo.codigo,
            "nome": ativo.nome or "",
            "tipo": ativo.tipo,
            "tipo_label": _asset_type_label(ativo.tipo),
            "mercado": ativo.mercado,
            "moeda": first_op.moeda,
            "quantidade": ZERO,
            "custo_posicao_brl": ZERO,
            "custo_posicao_original": ZERO,
            "custo_medio_unitario_brl": ZERO,
            "custo_medio_unitario_original": ZERO,
            "resultado_realizado_brl": ZERO,
            "total_compras_brl": ZERO,
            "total_vendas_brl": ZERO,
            "quantidade_comprada": ZERO,
            "quantidade_vendida": ZERO,
            "ultima_operacao": first_op.data_operacao,
            "bonificacao_custo_pendente": False,
        }
        states[asset_id] = state
        for _, _, _, entry_type, entry, bonus_entitlement in ordered_history(asset_operations, actions_by_asset.get(asset_id, []), date.today()):
            if entry_type == "ACTION":
                apply_corporate_action(state, entry, bonus_entitlement)
                continue
            op = entry
            qty = _d(op.quantidade)
            fx = _d(op.cambio_brl) or Decimal("1")
            total_brl = _d(op.valor_total) * fx
            if op.tipo == "COMPRA":
                state["total_compras_brl"] += total_brl
                state["quantidade_comprada"] += qty
                state["custo_posicao_brl"] += total_brl
                state["custo_posicao_original"] += _d(op.valor_total)
                state["quantidade"] += qty
            elif op.tipo == "VENDA":
                if state["quantidade"] > ZERO and qty <= state["quantidade"]:
                    avg_before = state["custo_posicao_brl"] / state["quantidade"]
                    custo_venda = avg_before * qty
                    state["resultado_realizado_brl"] += total_brl - custo_venda
                    state["total_vendas_brl"] += total_brl
                    state["quantidade_vendida"] += qty
                    state["quantidade"] -= qty
                    state["custo_posicao_brl"] -= custo_venda
                    custo_original_venda = state["custo_posicao_original"] / (state["quantidade"] + qty) * qty
                    state["custo_posicao_original"] -= custo_original_venda
                else:
                    # Não quebra a visualização em históricos inconsistentes.
                    state["total_vendas_brl"] += total_brl
                    state["quantidade_vendida"] += qty
                    state["quantidade"] -= qty
                    state["resultado_realizado_brl"] += total_brl
                    state["custo_posicao_brl"] = ZERO
                    state["custo_posicao_original"] = ZERO
            state["ultima_operacao"] = op.data_operacao

        if state["quantidade"] > ZERO:
            state["custo_medio_unitario_brl"] = state["custo_posicao_brl"] / state["quantidade"]
            state["custo_medio_unitario_original"] = state["custo_posicao_original"] / state["quantidade"]
        else:
            state["custo_medio_unitario_brl"] = ZERO
            state["custo_medio_unitario_original"] = ZERO

    current = [v for v in states.values() if v["quantidade"] > ZERO]
    current.sort(key=lambda x: x["codigo"])

    quotes, usd_brl, quote_errors = get_current_quotes(current)
    balances = cash_balances(usuario_id)
    if balances.get("USD", ZERO) != ZERO and usd_brl is None:
        try:
            from services.quote_service import get_currency_usd_brl
            usd_brl = get_currency_usd_brl()
        except Exception as exc:
            quote_errors.append(f"USD/BRL para o caixa: {exc}")

    total_cost = sum((v["custo_posicao_brl"] for v in current), ZERO)
    total_realized = sum((v["resultado_realizado_brl"] for v in states.values()), ZERO)
    total_purchases = sum((v["total_compras_brl"] for v in states.values()), ZERO)
    total_sales = sum((v["total_vendas_brl"] for v in states.values()), ZERO)

    from services.fixed_income_service import list_fixed_income
    fixed_income = list_fixed_income(usuario_id)
    fixed_income_positions = []
    fixed_income_cost = ZERO
    fixed_income_purchases = ZERO
    fixed_income_sales = ZERO
    fixed_income_realized = ZERO
    fixed_income_market = ZERO
    fixed_income_unrealized = ZERO
    fixed_income_complete = True
    fixed_income_errors = []
    fixed_income_ipca_estimado = []
    fixed_income_ipca_projetado_manual = []
    for item in fixed_income:
        fixed_income_purchases += item["aplicacoes"]
        fixed_income_sales += item["recebimentos"] - item["impostos_pagos"]
        fixed_income_realized += item["resultado_realizado_brl"]
        if item.get("calculation_error"):
            fixed_income_complete = False
            fixed_income_errors.append(f"{item['registro'].descricao}: {item['calculation_error']}")
        if item["quantidade"] <= ZERO:
            continue
        record = item["registro"]
        if item.get("ipca_estimado"):
            fixed_income_ipca_estimado.append(record.tesouro_titulo or record.descricao)
        if item.get("ipca_projecao_manual"):
            fixed_income_ipca_projetado_manual.append(record.tesouro_titulo or record.descricao)
        value = item["valor_mercado_brl"]
        if value is None:
            fixed_income_complete = False
            if not item.get("calculation_error"):
                reason = "sem cotação atual retornada pela BRAPI para o Tesouro Direto" if record.produto == "Tesouro Direto" else "valor atual não calculado"
                fixed_income_errors.append(f"{record.descricao}: {reason}.")
            continue
        cost = item["custo_posicao_brl"]
        fixed_income_cost += cost
        fixed_income_market += value
        fixed_income_unrealized += item["resultado_nao_realizado_brl"]
        fixed_income_positions.append({
            "renda_fixa_id": int(record.id),
            "codigo": item.get("tesouro_titulo_calculado") or record.tesouro_titulo or record.descricao,
            "tesouro_symbol": item.get("tesouro_symbol_calculado") or record.tesouro_symbol,
            "nome": record.emissor or "", "tipo": "RENDA_FIXA",
            "tipo_label": "Renda fixa", "produto": record.produto,
            "indexador": record.indexador, "moeda": "BRL",
            "quantidade": item["quantidade"], "custo_posicao_brl": cost,
            "valor_mercado_brl": value,
            "resultado_nao_realizado_brl": value - cost,
            "rentabilidade_pct": ((value - cost) / cost * Decimal("100")) if cost > ZERO else ZERO,
            "peso_carteira": ZERO, "data_aplicacao": record.data_aplicacao,
            "data_vencimento": record.data_vencimento,
            "preco_unitario_atual": item["preco_unitario_atual"],
            "imposto_estimado_brl": item["imposto_estimado_brl"],
            "aliquota_ir": item["aliquota_ir"], "data_cotacao": item["data_cotacao"],
            "tesouro_titulo": item.get("tesouro_titulo_calculado") or record.tesouro_titulo,
            "ipca_estimado": item.get("ipca_estimado", False),
            "ipca_projecao_manual": item.get("ipca_projecao_manual", False),
            "taxa_percentual": record.taxa_percentual, "isento_ir": record.isento_ir,
            "aplicacao_id": int(record.id),
        })
    total_cost += fixed_income_cost
    total_realized += fixed_income_realized
    total_purchases += fixed_income_purchases
    total_sales += fixed_income_sales

    from services.provento_service import proventos_summary
    prov_summary = proventos_summary(usuario_id, usd_brl=usd_brl)
    if usd_brl is None and prov_summary.get("cambio_usd_brl") is not None:
        usd_brl = prov_summary["cambio_usd_brl"]
    # Net distributions already paid are realized investment results.
    total_realized += prov_summary["liquido"]
    total_market = fixed_income_market

    for v in current:
        q = quotes.get(v["codigo"])
        v["cotacao_atual_original"] = q.price if q else None
        v["cotacao_moeda"] = q.currency if q else v["moeda"]
        v["variacao_dia_pct"] = q.change_percent if q else None
        v["cotacao_atual_brl"] = None
        v["valor_mercado_brl"] = None
        v["resultado_nao_realizado_brl"] = None
        v["rentabilidade_pct"] = None
        v["atualizado_em"] = q.updated_at if q else None
        v["bonificacao_custo_pendente"] = bool(v.get("bonificacao_custo_pendente", False))

        if q:
            if v["moeda"] == "USD":
                if usd_brl is not None:
                    v["cotacao_atual_brl"] = q.price * usd_brl
                    v["valor_mercado_brl"] = v["quantidade"] * v["cotacao_atual_brl"]
            else:
                v["cotacao_atual_brl"] = q.price
                v["valor_mercado_brl"] = v["quantidade"] * q.price

        if v["valor_mercado_brl"] is not None:
            total_market += v["valor_mercado_brl"]
            v["resultado_nao_realizado_brl"] = v["valor_mercado_brl"] - v["custo_posicao_brl"]
            if v["custo_posicao_brl"]:
                v["rentabilidade_pct"] = (v["resultado_nao_realizado_brl"] / v["custo_posicao_brl"]) * Decimal("100")

    receivables_brl = prov_summary["a_receber_brl"]
    total_market += receivables_brl

    cash_brl = balances.get("BRL", ZERO)
    cash_usd = balances.get("USD", ZERO)
    cash_value_brl = cash_brl + (cash_usd * usd_brl if usd_brl is not None else ZERO)
    wealth = total_market + cash_value_brl
    fx_complete = cash_usd == ZERO or usd_brl is not None
    market_complete = all(v.get("valor_mercado_brl") is not None for v in current) and fixed_income_complete
    receivables_complete = prov_summary["a_receber_completo"]
    wealth_available = market_complete and fx_complete and receivables_complete
    result_available = market_complete and receivables_complete
    confirmed_dividends = prov_summary["liquido"]
    resultado_total = (
        total_market + total_sales + confirmed_dividends - total_purchases
        if result_available else None
    )
    rentabilidade_total_pct = (
        (resultado_total / total_purchases) * Decimal("100")
        if total_purchases > ZERO and result_available else None
    )

    for v in current:
        v["peso_carteira"] = (
            (v["valor_mercado_brl"] / wealth) * Decimal("100")
            if v["valor_mercado_brl"] is not None and wealth_available and wealth > ZERO else ZERO
        )
    for position in fixed_income_positions:
        position["peso_carteira"] = (
            position["valor_mercado_brl"] / wealth * Decimal("100")
            if wealth_available and wealth > ZERO else ZERO
        )

    return {
        "posicoes": current,
        "renda_fixa_posicoes": fixed_income_positions,
        "renda_fixa_erros": fixed_income_errors,
        "renda_fixa_ipca_estimado": sorted(set(fixed_income_ipca_estimado)),
        "renda_fixa_ipca_projecao_manual": sorted(set(fixed_income_ipca_projetado_manual)),
        "bonificacao_custo_pendente": [v["codigo"] for v in states.values() if v.get("bonificacao_custo_pendente")],
        "ativos": list(states.values()),
        "total_custo_brl": total_cost,
        "patrimonio_brl": wealth if wealth_available else None,
        "valor_mercado_brl": total_market,
        "saldo_caixa_brl": cash_brl,
        "saldo_caixa_usd": cash_usd,
        "valor_caixa_brl": cash_value_brl if fx_complete else None,
        "aportes_liquidos_brl": total_purchases,
        "resultado_realizado_brl": total_realized,
        "resultado_nao_realizado_brl": sum((v["resultado_nao_realizado_brl"] for v in current if v["resultado_nao_realizado_brl"] is not None), ZERO) + fixed_income_unrealized,
        "resultado_total_brl": resultado_total,
        "proventos_bruto_brl": prov_summary["bruto"],
        "proventos_imposto_brl": prov_summary["imposto"],
        "proventos_liquido_brl": prov_summary["liquido"],
        "proventos_reinvestido_brl": prov_summary["reinvestido"],
        "proventos_disponivel_brl": prov_summary["disponivel"],
        "proventos_a_receber_brl": receivables_brl,
        "proventos_a_receber_usd": prov_summary["a_receber_usd"],
        "proventos_a_receber_quantidade": prov_summary["a_receber_quantidade"],
        "proventos_a_receber_sem_imposto": prov_summary["a_receber_sem_imposto"],
        "proventos_a_receber_sem_cambio": prov_summary["a_receber_sem_cambio"],
        "proventos_recebiveis_completos": receivables_complete,
        "resultado_economico_com_proventos_brl": resultado_total,
        "rentabilidade_total_pct": rentabilidade_total_pct,
        "total_compras_brl": total_purchases,
        "total_vendas_brl": total_sales,
        "quantidade_ativos": len(current) + len(fixed_income_positions),
        "usd_brl": usd_brl,
        "quote_errors": quote_errors,
    }


def list_portfolio_asset_ids(usuario_id: int) -> list[int]:
    portfolio = calculate_portfolio(usuario_id)
    return [int(v["ativo_id"]) for v in portfolio["posicoes"]]


