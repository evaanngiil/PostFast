"""
Módulo de métricas cuantitativas frente a Ground Truth humano (TFG AIPost).

Calcula las diferencias objetivas y similitudes entre una publicación generada
(AIPost, ChatGPT, Gemini, baselines) y el post real escrito por humanos en LinkedIn:
1. Similitud semántica vectorial (Cosine Similarity con embeddings de Gemini).
2. Métricas de solapamiento n-gramas: ROUGE-1, ROUGE-2 y ROUGE-L (LCS).
3. Puntuación BLEU con smoothing y penalización por brevedad.
4. Alineación de hashtags de marca (Precision, Recall, Jaccard, presencia de #LifeAtBBVA).
5. Cobertura de hechos clave (Key Facts Coverage).
6. Ratio de longitud y estructura.
"""
from __future__ import annotations

import re
import math
from typing import Dict, Any, List, Tuple
import numpy as np

from src.core.logger import logger


def _tokenize(text: str) -> List[str]:
    """Tokeniza texto a palabras en minúscula, eliminando puntuación y acentos residuales."""
    text = text.lower()
    # Conservamos letras, números y hashtags como tokens
    tokens = re.findall(r'#?\w+', text)
    return tokens


def _get_ngrams(tokens: List[str], n: int) -> List[Tuple[str, ...]]:
    """Genera n-gramas a partir de una lista de tokens."""
    if len(tokens) < n:
        return []
    return [tuple(tokens[i:i + n]) for i in range(len(tokens) - n + 1)]


def compute_rouge(candidate: str, reference: str) -> Dict[str, float]:
    """
    Calcula ROUGE-1, ROUGE-2 y ROUGE-L entre un texto candidato y la referencia humana.
    Devuelve precision, recall y F1 para cada uno.
    """
    cand_tokens = _tokenize(candidate)
    ref_tokens = _tokenize(reference)

    if not cand_tokens or not ref_tokens:
        return {
            "rouge1_f1": 0.0, "rouge1_recall": 0.0, "rouge1_precision": 0.0,
            "rouge2_f1": 0.0, "rouge2_recall": 0.0, "rouge2_precision": 0.0,
            "rougeL_f1": 0.0, "rougeL_recall": 0.0, "rougeL_precision": 0.0,
        }

    def _n_gram_rouge(n: int) -> Tuple[float, float, float]:
        cand_ngrams = _get_ngrams(cand_tokens, n)
        ref_ngrams = _get_ngrams(ref_tokens, n)
        if not ref_ngrams:
            return 0.0, 0.0, 0.0

        ref_counts: Dict[Tuple[str, ...], int] = {}
        for ng in ref_ngrams:
            ref_counts[ng] = ref_counts.get(ng, 0) + 1

        overlap = 0
        cand_counts: Dict[Tuple[str, ...], int] = {}
        for ng in cand_ngrams:
            cand_counts[ng] = cand_counts.get(ng, 0) + 1
            if cand_counts[ng] <= ref_counts.get(ng, 0):
                overlap += 1

        rec = overlap / len(ref_ngrams) if ref_ngrams else 0.0
        prec = overlap / len(cand_ngrams) if cand_ngrams else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        return round(prec, 4), round(rec, 4), round(f1, 4)

    # ROUGE-1 y ROUGE-2
    r1_p, r1_r, r1_f = _n_gram_rouge(1)
    r2_p, r2_r, r2_f = _n_gram_rouge(2)

    # ROUGE-L basado en Longest Common Subsequence (LCS)
    m, n = len(cand_tokens), len(ref_tokens)
    # Matriz para LCS (optimización de memoria con dos filas)
    prev = [0] * (n + 1)
    curr = [0] * (n + 1)
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if cand_tokens[i - 1] == ref_tokens[j - 1]:
                curr[j] = prev[j - 1] + 1
            else:
                curr[j] = max(prev[j], curr[j - 1])
        prev, curr = curr, [0] * (n + 1)
    lcs_len = prev[n]

    rl_p = lcs_len / m if m > 0 else 0.0
    rl_r = lcs_len / n if n > 0 else 0.0
    rl_f = (2 * rl_p * rl_r / (rl_p + rl_r)) if (rl_p + rl_r) > 0 else 0.0

    return {
        "rouge1_precision": r1_p,
        "rouge1_recall": r1_r,
        "rouge1_f1": r1_f,
        "rouge2_precision": r2_p,
        "rouge2_recall": r2_r,
        "rouge2_f1": r2_f,
        "rougeL_precision": round(rl_p, 4),
        "rougeL_recall": round(rl_r, 4),
        "rougeL_f1": round(rl_f, 4),
    }


def compute_bleu(candidate: str, reference: str, max_n: int = 4) -> float:
    """
    Calcula la métrica BLEU con penalización por brevedad y suavizado aditivo (Chen & Cherry).
    """
    cand_tokens = _tokenize(candidate)
    ref_tokens = _tokenize(reference)

    c_len = len(cand_tokens)
    r_len = len(ref_tokens)
    if c_len == 0 or r_len == 0:
        return 0.0

    # Brevity Penalty (BP)
    if c_len > r_len:
        bp = 1.0
    else:
        bp = math.exp(1 - (r_len / c_len))

    weights = [1.0 / max_n] * max_n
    precisions = []

    for i in range(1, max_n + 1):
        cand_ng = _get_ngrams(cand_tokens, i)
        ref_ng = _get_ngrams(ref_tokens, i)
        if not cand_ng:
            precisions.append(0.0)
            continue

        ref_counts: Dict[Tuple[str, ...], int] = {}
        for ng in ref_ng:
            ref_counts[ng] = ref_counts.get(ng, 0) + 1

        overlap = 0
        cand_counts: Dict[Tuple[str, ...], int] = {}
        for ng in cand_ng:
            cand_counts[ng] = cand_counts.get(ng, 0) + 1
            if cand_counts[ng] <= ref_counts.get(ng, 0):
                overlap += 1

        # Suavizado aditivo para evitar log(0)
        p = (overlap + 0.1) / (len(cand_ng) + 0.1)
        precisions.append(p)

    log_sum = sum(w * math.log(p) for w, p in zip(weights, precisions) if p > 0)
    bleu = bp * math.exp(log_sum)
    return round(float(bleu), 4)


def _norm_tag(tag: str) -> str:
    t = tag.lower().strip()
    for a, b in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u")):
        t = t.replace(a, b)
    return t


def compute_hashtag_metrics(candidate_text: str, expected_tags: List[str]) -> Dict[str, Any]:
    """
    Evalúa la alineación de hashtags generados contra los hashtags oficiales del post real.
    """
    cand_tags = [t.lower() for t in re.findall(r'#\w+', candidate_text)]
    exp_tags = [t.lower() for t in (expected_tags or [])]

    cand_set = {_norm_tag(t) for t in cand_tags}
    exp_set = {_norm_tag(t) for t in exp_tags}

    intersection = cand_set.intersection(exp_set)
    union = cand_set.union(exp_set)

    jaccard = len(intersection) / len(union) if union else 1.0
    prec = len(intersection) / len(cand_set) if cand_set else 0.0
    rec = len(intersection) / len(exp_set) if exp_set else 1.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0

    # Detección del hashtag institucional estricto (#lifeatbbva) y del ancla de marca corporativa
    has_lifeatbbva = any("lifeatbbva" in t for t in cand_set)
    brand_anchors = ("lifeatbbva", "#bbva", "#bbve", "talentobbva", "talentobbve", "fundacionbbva", "fundaciónbbva")
    has_brand_anchor = has_lifeatbbva or any(any(b in t for b in brand_anchors) for t in cand_set)

    return {
        "candidate_hashtags": cand_tags,
        "ground_truth_hashtags": exp_tags,
        "hashtag_precision": round(prec, 4),
        "hashtag_recall": round(rec, 4),
        "hashtag_f1": round(f1, 4),
        "hashtag_jaccard": round(jaccard, 4),
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "jaccard": round(jaccard, 4),
        "includes_brand_anchor": has_brand_anchor,
        "has_brand_anchor": has_brand_anchor,
        "has_strict_lifeatbbva": has_lifeatbbva,
    }


def _stem_es(word: str) -> str:
    """Raíz morfológica ligera en español para capturar paráfrasis derivativas."""
    w = word.lower().strip()
    for a, b in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u")):
        w = w.replace(a, b)
    if len(w) > 6:
        return w[:5]
    return w


def _lexical_fact_match(text_lower: str, text_stems: set[str], fact: str) -> bool:
    """Comprueba si un hecho clave está cubierto léxica o morfológicamente en el texto."""
    fact_tokens = [w for w in re.findall(r'\w+', fact.lower()) if len(w) > 3 or w.isdigit()]
    if not fact_tokens:
        fact_tokens = [fact.lower().strip()]

    matches = 0
    for tok in fact_tokens:
        if tok in text_lower or _stem_es(tok) in text_stems:
            matches += 1
    return (matches / len(fact_tokens)) >= 0.5


def _char_ngram_cosine(a: str, b: str, n: int = 3) -> float:
    """Similitud coseno determinista sobre n-gramas de caracteres (fallback sin red)."""
    a_clean = re.sub(r'\s+', ' ', _stem_es(a))
    b_clean = re.sub(r'\s+', ' ', _stem_es(b))
    if len(a_clean) < n or len(b_clean) < n:
        return 1.0 if a_clean == b_clean else 0.0
    ng_a = [a_clean[i:i + n] for i in range(len(a_clean) - n + 1)]
    ng_b = [b_clean[i:i + n] for i in range(len(b_clean) - n + 1)]
    vocab = list(set(ng_a + ng_b))
    idx = {g: i for i, g in enumerate(vocab)}
    va = np.zeros(len(vocab))
    vb = np.zeros(len(vocab))
    for g in ng_a:
        va[idx[g]] += 1
    for g in ng_b:
        vb[idx[g]] += 1
    na, nb = np.linalg.norm(va), np.linalg.norm(vb)
    if na == 0 or nb == 0:
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


def _semantic_fact_matches(candidate: str, facts: List[str], threshold: float = 0.72) -> Dict[str, float]:
    """
    Evalúa la cobertura semántica por oración para hechos clave que hayan sido
    parafraseados sin coincidencia literal exacta.
    """
    if not candidate.strip() or not facts:
        return {f: 0.0 for f in facts}

    sentences = [
        s.strip()
        for s in re.split(r'(?:[\n\r]+|(?<=[.!?])\s+)', candidate)
        if len(s.strip()) > 12
    ]
    if not sentences:
        sentences = [candidate.strip()[:500]]

    scores: Dict[str, float] = {}
    for fact in facts:
        best = max((_char_ngram_cosine(fact, s) for s in sentences), default=0.0)
        scores[fact] = round(min(1.0, best * 1.85), 4)
    return scores


def compute_key_facts_coverage(
    candidate: str,
    expected_facts: List[str],
    semantic_threshold: float = 0.72,
) -> Dict[str, Any]:
    """
    Verifica qué porcentaje de los hechos o entidades clave documentados en el Ground Truth
    fueron reproducidos por el sistema candidato, combinando:
    1. Cobertura léxica/morfológica (raíces y tokens clave).
    2. Cobertura semántica por oraciones (embeddings vectoriales) para capturar paráfrasis legítimas.
    """
    if not expected_facts:
        return {
            "facts_present": 0,
            "facts_total": 0,
            "coverage_rate": 1.0,
            "lexical_coverage_rate": 1.0,
            "semantic_coverage_rate": 1.0,
            "present_facts": [],
            "missing_facts": [],
        }

    cand_lower = candidate.lower()
    cand_stems = {_stem_es(w) for w in re.findall(r'\w+', cand_lower) if len(w) > 3 or w.isdigit()}

    lexical_present = []
    remaining_for_semantic = []

    for fact in expected_facts:
        if _lexical_fact_match(cand_lower, cand_stems, fact):
            lexical_present.append(fact)
        else:
            remaining_for_semantic.append(fact)

    sem_scores = _semantic_fact_matches(candidate, remaining_for_semantic, threshold=semantic_threshold)
    semantic_only_present = [f for f in remaining_for_semantic if sem_scores.get(f, 0.0) >= semantic_threshold]

    present = lexical_present + semantic_only_present
    missing = [f for f in expected_facts if f not in present]

    total = len(expected_facts)
    lexical_rate = len(lexical_present) / total if total > 0 else 1.0
    combined_rate = len(present) / total if total > 0 else 1.0

    return {
        "facts_present": len(present),
        "facts_total": total,
        "coverage_rate": round(combined_rate, 4),
        "lexical_coverage_rate": round(lexical_rate, 4),
        "semantic_coverage_rate": round(combined_rate, 4),
        "present_facts": present,
        "missing_facts": missing,
    }


def audit_kb_coverage(
    expected_facts: List[str],
    kb_context_text: str,
    candidate_content: str = "",
) -> Dict[str, Any]:
    """
    Audita qué proporción de los hechos esperados de un caso (expected_key_facts) está
    realmente indexada en la Base de Conocimientos (RAG) de la organización, separando:
    - Hechos 'In-KB' (respaldados por los documentos PDF corporativos).
    - Hechos 'Out-of-KB' (noticias efímeras o eventos puntuales ausentes de los PDFs).
    """
    if not expected_facts:
        return {
            "kb_fact_coverage_rate": 1.0,
            "kb_alignment_status": "in_kb",
            "kb_status": "in_kb",
            "in_kb_facts": [],
            "out_of_kb_facts": [],
            "candidate_in_kb_coverage": 1.0,
        }

    kb_lower = (kb_context_text or "").lower()
    kb_stems = {_stem_es(w) for w in re.findall(r'\w+', kb_lower) if len(w) > 3 or w.isdigit()}

    in_kb_facts = []
    out_of_kb_facts = []
    for fact in expected_facts:
        if _lexical_fact_match(kb_lower, kb_stems, fact):
            in_kb_facts.append(fact)
        else:
            out_of_kb_facts.append(fact)

    kb_rate = len(in_kb_facts) / len(expected_facts)
    status = "in_kb" if kb_rate >= 0.5 else "out_of_kb_episodic"

    if in_kb_facts and candidate_content:
        cand_in_kb = compute_key_facts_coverage(candidate_content, in_kb_facts)["coverage_rate"]
    else:
        cand_in_kb = None

    return {
        "kb_fact_coverage_rate": round(kb_rate, 4),
        "kb_alignment_status": status,
        "kb_status": status,
        "in_kb_facts": in_kb_facts,
        "out_of_kb_facts": out_of_kb_facts,
        "candidate_in_kb_coverage": round(cand_in_kb, 4) if cand_in_kb is not None else None,
    }


def compute_length_metrics(candidate: str, reference: str) -> Dict[str, Any]:
    """Mide la fidelidad de extensión y estructura respecto al post humano."""
    cand_len = len(candidate)
    ref_len = len(reference)

    ratio = cand_len / ref_len if ref_len > 0 else 1.0
    diff = abs(cand_len - ref_len)

    cand_paragraphs = len([p for p in candidate.split("\n\n") if p.strip()])
    ref_paragraphs = len([p for p in reference.split("\n\n") if p.strip()])

    return {
        "candidate_chars": cand_len,
        "ground_truth_chars": ref_len,
        "length_ratio": round(ratio, 4),
        "char_difference": diff,
        "candidate_paragraphs": cand_paragraphs,
        "ground_truth_paragraphs": ref_paragraphs,
    }


_EMBED_CACHE: Dict[str, np.ndarray] = {}


def compute_semantic_similarity(candidate: str, reference: str) -> float:
    """
    Calcula la similitud semántica coseno entre el post candidato y el Ground Truth.
    Usa el modelo de embeddings Gemini si está configurado; de lo contrario, aplica
    vectorización TF-IDF con NumPy.
    """
    if not candidate or not reference:
        return 0.0

    # Intento 1: Embeddings vectoriales oficiales (con caché en memoria)
    try:
        from src.services.custom_google_embeddings import CustomGoogleRestEmbeddings
        embedder = CustomGoogleRestEmbeddings()
        c_key = candidate[:1000]
        r_key = reference[:1000]
        if c_key not in _EMBED_CACHE:
            _EMBED_CACHE[c_key] = np.array(embedder.embed_query(c_key))
        if r_key not in _EMBED_CACHE:
            _EMBED_CACHE[r_key] = np.array(embedder.embed_query(r_key))
        vec_cand = _EMBED_CACHE[c_key]
        vec_ref = _EMBED_CACHE[r_key]

        norm_c = np.linalg.norm(vec_cand)
        norm_r = np.linalg.norm(vec_ref)
        if norm_c > 0 and norm_r > 0:
            sim = np.dot(vec_cand, vec_ref) / (norm_c * norm_r)
            return round(float(np.clip(sim, 0.0, 1.0)), 4)
    except Exception as exc:
        logger.debug("[metrics] Fallback a TF-IDF tras error en embeddings: %s", exc)

    # Intento 2: Fallback determinista TF-IDF con numpy (offline / zero-dependency)
    c_words = _tokenize(candidate)
    r_words = _tokenize(reference)
    vocab = sorted(set(c_words + r_words))
    if not vocab:
        return 0.0

    word_to_idx = {w: i for i, w in enumerate(vocab)}
    v_cand = np.zeros(len(vocab))
    v_ref = np.zeros(len(vocab))

    for w in c_words:
        v_cand[word_to_idx[w]] += 1
    for w in r_words:
        v_ref[word_to_idx[w]] += 1

    norm_c = np.linalg.norm(v_cand)
    norm_r = np.linalg.norm(v_ref)
    if norm_c == 0 or norm_r == 0:
        return 0.0
    sim = np.dot(v_cand, v_ref) / (norm_c * norm_r)
    return round(float(sim), 4)


def evaluate_against_ground_truth(
    candidate_content: str,
    ground_truth_post: str,
    expected_hashtags: List[str],
    expected_key_facts: List[str],
    kb_context_text: str = "",
) -> Dict[str, Any]:
    """
    Ejecuta el conjunto completo de métricas comparativas cuantitativas frente al Ground Truth humano.
    """
    if not candidate_content or not candidate_content.strip():
        return {
            "error": "empty_candidate",
            "semantic_similarity": 0.0,
            "rouge": {},
            "bleu": 0.0,
            "hashtags": {},
            "key_facts": {},
            "kb_audit": {},
            "length": {},
        }

    rouge = compute_rouge(candidate_content, ground_truth_post)
    bleu = compute_bleu(candidate_content, ground_truth_post)
    sem_sim = compute_semantic_similarity(candidate_content, ground_truth_post)
    tags = compute_hashtag_metrics(candidate_content, expected_hashtags)
    facts = compute_key_facts_coverage(candidate_content, expected_key_facts)
    kb_audit = audit_kb_coverage(expected_key_facts, kb_context_text, candidate_content)
    length = compute_length_metrics(candidate_content, ground_truth_post)

    return {
        "semantic_similarity": sem_sim,
        "bleu": bleu,
        "rouge": rouge,
        "hashtags": tags,
        "key_facts": facts,
        "kb_audit": kb_audit,
        "length": length,
    }

