"""
Juez LLM ciego para la evaluación comparativa (pairwise, aleatorizado y panel multi-juez).

Metodología anti-sesgo:
- El juez usa modelos DISTINTOS al generador (`JUDGE_LLM` / panel de jueces) para mitigar la
  auto-preferencia.
- Comparación por pares con orden A/B aleatorizado por caso (mitiga el sesgo
  de posición) y sin revelar qué sistema produjo cada texto.
- Soporte de Jurado Multi-Juez (*Jury of LLMs*) con inversión cruzada de posición (A/B vs B/A)
  y cálculo del coeficiente Kappa de Cohen (acuerdo inter-juez).
- Rúbrica cerrada de 5 dimensiones puntuadas 1-5 + veredicto global.
"""
import os
import random
from collections import Counter
from typing import Dict, Any, List

from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel, Field

from src.core.constants import JUDGE_LLM, GENAI_API_KEY
from src.core.logger import logger

DEFAULT_JURY_MODELS = [
    m.strip()
    for m in os.getenv("AIPOST_JURY_MODELS", f"{JUDGE_LLM},gemini-2.5-flash").split(",")
    if m.strip()
]


class DimensionScores(BaseModel):
    brand_fidelity: int = Field(description="1-5: fidelidad a la identidad, productos y tono reales de la empresa descrita en el contexto.")
    factual_grounding: int = Field(description="1-5: ausencia de datos que suenen inventados; anclaje en información del contexto.")
    linkedin_craft: int = Field(description="1-5: calidad del hook, estructura escaneable, CTA y hashtags adecuados a LinkedIn.")
    originality: int = Field(description="1-5: aporta un ángulo propio, no suena a plantilla genérica de IA.")
    strategic_value: int = Field(description="1-5: probabilidad de generar engagement y valor de negocio para la empresa.")


class PairVerdict(BaseModel):
    scores_a: DimensionScores = Field(description="Puntuaciones del Post A.")
    scores_b: DimensionScores = Field(description="Puntuaciones del Post B.")
    winner: str = Field(description="'A', 'B' o 'TIE' según cuál publicarías como responsable de la marca.")
    rationale: str = Field(description="Justificación breve (2-3 frases) del veredicto.")


JUDGE_PROMPT = """Eres un Director de Marketing y Comunicación senior evaluando a ciegas dos borradores de post de LinkedIn para tu empresa. No sabes qué herramienta produjo cada uno.

**Contexto real de la empresa (resumen; la base de conocimientos completa es más amplia):**
{company_context}

**Petición original:**
"{prompt}"

**Post A:**
---
{post_a}
---

**Post B:**
---
{post_b}
---

**Auditoría factual independiente (mismo auditor para ambos posts; verificación claim-por-claim contra la base de conocimientos COMPLETA de la empresa y fuentes web):**
- Post A: {audit_a}
- Post B: {audit_b}

**Instrucciones de evaluación:**
1. Para la dimensión `factual_grounding`, la auditoría factual es tu evidencia PRINCIPAL: no marques como inventado un dato que la auditoría verificó (el contexto de arriba es solo un resumen parcial), y penaliza con dureza las afirmaciones que la auditoría señala SIN evidencia.
2. Penaliza superlativos indemostrables, placeholders sin rellenar y contenido genérico intercambiable entre empresas.
3. Evalúa AMBOS posts con la rúbrica (1=muy deficiente, 5=excelente) y decide cuál publicarías.

Responde en el formato estructurado solicitado.
"""


def _single_judge_pass(
    model_name: str,
    prompt: str,
    output_1: str,
    output_2: str,
    company_context: str,
    system_1: str,
    system_2: str,
    flipped: bool,
    audit_1: str,
    audit_2: str,
) -> Dict[str, Any]:
    """Ejecuta una pasada individual de un modelo juez con un orden A/B dado."""
    post_a, post_b = (output_2, output_1) if flipped else (output_1, output_2)
    sys_a, sys_b = (system_2, system_1) if flipped else (system_1, system_2)
    audit_a, audit_b = (audit_2, audit_1) if flipped else (audit_1, audit_2)

    llm = ChatGoogleGenerativeAI(model=model_name, google_api_key=GENAI_API_KEY, temperature=0.0)
    structured = llm.with_structured_output(PairVerdict)

    verdict = structured.invoke(JUDGE_PROMPT.format(
        company_context=company_context[:10000],
        prompt=prompt,
        post_a=post_a[:4000],
        post_b=post_b[:4000],
        audit_a=audit_a,
        audit_b=audit_b,
    ))

    winner_letter = verdict.winner.strip().upper()
    if winner_letter == "A":
        winner_system = sys_a
    elif winner_letter == "B":
        winner_system = sys_b
    else:
        winner_system = "TIE"

    return {
        "winner_system": winner_system,
        "flipped": flipped,
        "scores": {
            sys_a: verdict.scores_a.model_dump(),
            sys_b: verdict.scores_b.model_dump(),
        },
        "rationale": verdict.rationale,
        "judge_model": model_name,
    }


def compute_cohens_kappa(votes_j1: List[str], votes_j2: List[str]) -> Dict[str, Any]:
    """
    Calcula el coeficiente Kappa de Cohen (acuerdo inter-juez corrigiendo el azar)
    y la tasa de acuerdo directo entre dos jueces sobre una lista de duelos.
    """
    if not votes_j1 or not votes_j2 or len(votes_j1) != len(votes_j2):
        return {"cohens_kappa": 0.0, "agreement_rate": 0.0, "n_pairs": 0}

    n = len(votes_j1)
    categories = sorted(set(votes_j1) | set(votes_j2))
    observed_matches = sum(1 for v1, v2 in zip(votes_j1, votes_j2) if v1 == v2)
    p_o = observed_matches / n

    counts_1 = Counter(votes_j1)
    counts_2 = Counter(votes_j2)
    p_e = sum((counts_1[c] / n) * (counts_2[c] / n) for c in categories)

    if abs(1.0 - p_e) < 1e-9:
        kappa = 1.0 if abs(p_o - 1.0) < 1e-9 else 0.0
    else:
        kappa = (p_o - p_e) / (1.0 - p_e)

    return {
        "cohens_kappa": round(float(kappa), 4),
        "agreement_rate": round(float(p_o), 4),
        "expected_chance_agreement": round(float(p_e), 4),
        "n_pairs": n,
    }


def judge_pair(
    prompt: str,
    output_1: str,
    output_2: str,
    company_context: str,
    system_1: str,
    system_2: str,
    rng: random.Random | None = None,
    audit_1: str = "No disponible.",
    audit_2: str = "No disponible.",
    judge_models: List[str] | None = None,
) -> Dict[str, Any]:
    """
    Compara dos salidas a ciegas con orden aleatorizado. Si se especifican varios
    modelos en `judge_models`, ejecuta un Panel Multi-Juez con inversión cruzada de
    posición (A/B en el juez 1, B/A en el juez 2) para eliminar el sesgo posicional.
    """
    rng = rng or random.Random()
    base_flipped = rng.random() < 0.5
    models = judge_models if judge_models else [JUDGE_LLM]

    jury_votes = []
    for idx, model_name in enumerate(models):
        # Inversión cruzada de orden en jueces pares/impares para neutralizar sesgo A/B
        pass_flipped = base_flipped if (idx % 2 == 0) else (not base_flipped)
        try:
            res = _single_judge_pass(
                model_name=model_name,
                prompt=prompt,
                output_1=output_1,
                output_2=output_2,
                company_context=company_context,
                system_1=system_1,
                system_2=system_2,
                flipped=pass_flipped,
                audit_1=audit_1,
                audit_2=audit_2,
            )
            jury_votes.append(res)
        except Exception as exc:
            logger.error("[judge] Fallo del juez LLM (%s): %s", model_name, exc)

    if not jury_votes:
        return {"error": "Todos los modelos del jurado fallaron."}

    if len(jury_votes) == 1:
        single = jury_votes[0]
        single["jury_votes"] = jury_votes
        single["unanimous"] = True
        return single

    # Agregación del panel de jueces: voto mayoritario + promedio de dimensiones
    dims = ["brand_fidelity", "factual_grounding", "linkedin_craft", "originality", "strategic_value"]
    agg_scores: Dict[str, Dict[str, float]] = {system_1: {}, system_2: {}}
    for sys_name in (system_1, system_2):
        for d in dims:
            vals = [v["scores"][sys_name][d] for v in jury_votes if sys_name in v.get("scores", {})]
            agg_scores[sys_name][d] = round(sum(vals) / len(vals), 2) if vals else 0.0

    vote_counts = Counter(v["winner_system"] for v in jury_votes)
    top_two = vote_counts.most_common(2)
    if len(top_two) == 1 or top_two[0][1] > top_two[1][1]:
        final_winner = top_two[0][0]
    else:
        # Desempate por puntuación total media en las 5 dimensiones
        tot_1 = sum(agg_scores[system_1].values())
        tot_2 = sum(agg_scores[system_2].values())
        if abs(tot_1 - tot_2) < 0.25:
            final_winner = "TIE"
        else:
            final_winner = system_1 if tot_1 > tot_2 else system_2

    unanimous = len(set(v["winner_system"] for v in jury_votes)) == 1
    combined_rationale = " | ".join(f"[{v['judge_model']}] {v['rationale']}" for v in jury_votes)

    return {
        "winner_system": final_winner,
        "flipped": base_flipped,
        "scores": agg_scores,
        "rationale": combined_rationale,
        "judge_model": "+".join(v["judge_model"] for v in jury_votes),
        "jury_votes": jury_votes,
        "unanimous": unanimous,
    }

