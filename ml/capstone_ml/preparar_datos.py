"""Preparación de los datos (CRISP-DM, fase 3): de la base cruda al dataset de modelado, con registro de limpieza.

Uso (desde ml/):
    python -m capstone_ml.preparar_datos --out CARPETA [--pendientes pendientes.csv] [--correcciones correcciones.csv]

Escribe en CARPETA:
    01_datos_crudos.csv       campos anotados en las fichas, sin derivados (incluye los registros pendientes, marcados)
    02_dataset_procesado.csv  una fila por participante incluido: predictores, resultados utilizables y alertas
    03_diccionario_datos.csv  cada columna del dataset procesado, su unidad y cómo se calcula
    04_registro_limpieza.md   controles aplicados, resultados y decisiones
No imputa, no corrige y no elimina valores en silencio.
"""
from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

from .config import COMPONENTS, DEFAULT_DATASET, EXTENDED_X, MEASURES, REPEATABILITY_THRESHOLDS
from .data import CALCULATED_COLUMNS, load_sessions, read_validation_ranges
from .quality import duplicated_ids, eligibility, missing_required, recompute_check, repeatability_flags

LOTES = [(1, 5), (6, 30), (31, 60), (61, 67), (68, 75), (76, 94), (95, 97), (98, 120)]
X_NAMES = {c: c.replace("_prom", "") for c in EXTENDED_X}


def lote(code: str) -> str:
    n = int(str(code)[1:])
    for a, b in LOTES:
        if a <= n <= b:
            return f"P{a:03d}-P{b:03d}"
    return "otro"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--pendientes", type=Path, help="CSV con registros crudos que aún no se verifican (no entran al dataset).")
    ap.add_argument("--correcciones", type=Path, help="CSV con las correcciones hechas a fichas (id, campo, antes, ahora, motivo).")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)

    df = load_sessions(a.dataset)
    df = df[df["sexo"].notna()].reset_index(drop=True)
    inputs = [c for c in df.columns if c not in CALCULATED_COLUMNS and c not in ("sexo_f", "fuente")]

    # ---------------- 01 datos crudos
    raw = df[inputs].copy()
    raw.insert(1, "estado", "incluido")
    pend = None
    if a.pendientes and a.pendientes.exists():
        pend = pd.read_csv(a.pendientes, encoding="utf-8-sig")
        p = pend.reindex(columns=inputs)
        p.insert(1, "estado", "pendiente de verificación (no entra al dataset)")
        raw = pd.concat([raw, p], ignore_index=True)
    if "fecha" in raw.columns:
        raw["fecha"] = pd.to_datetime(raw["fecha"], errors="coerce").dt.strftime("%Y-%m-%d")
    raw.to_csv(a.out / "01_datos_crudos.csv", index=False, encoding="utf-8-sig")

    # ---------------- 02 dataset procesado
    elig = eligibility(df)
    flags = repeatability_flags(df)
    out = pd.DataFrame({"id_participante": df["id_participante"], "lote": df["id_participante"].map(lote), "edad_anios": df["edad_anios"].astype(int),
                        "sexo": df["sexo"], "sexo_f": df["sexo_f"].astype(int)})
    for c in EXTENDED_X:
        out[X_NAMES[c]] = df[c].round(2)
    out["imc_kg_m2"] = df["imc_kg_m2"].round(2)
    why: dict[str, list[str]] = {}
    for comp in COMPONENTS:
        col = f"{comp.key}_{comp.target}"
        out[col] = df[comp.target].where(elig.masks[comp.key])
        for pid, reason in elig.reasons[comp.key].items():
            why.setdefault(pid, []).append(f"{comp.key}: {reason}")
    out["resultados_excluidos"] = out["id_participante"].map(lambda i: "; ".join(why.get(i, [])))
    out["alertas_repetibilidad"] = out["id_participante"].map(lambda i: int((flags["id_participante"] == i).sum()))
    out.to_csv(a.out / "02_dataset_procesado.csv", index=False, encoding="utf-8-sig")

    # ---------------- 03 diccionario
    dic = [("id_participante", "código", "Código seudonimizado"), ("lote", "texto", "Grupo de recolección según el orden de las sesiones"),
           ("edad_anios", "años", "Edad cumplida"), ("sexo", "M/F", "Sexo de referencia"), ("sexo_f", "0/1", "1 si es mujer")]
    units = {"peso_kg": "kg"}
    for c in EXTENDED_X:
        n = X_NAMES[c]
        dic.append((n, units.get(n, "cm"), f"Promedio de las dos lecturas ({n}_1 y {n}_2)"))
    dic.append(("imc_kg_m2", "kg/m²", "peso / (talla en metros)²"))
    how = {"Y1": "Valor de la balanza de bioimpedancia", "Y2": "min × 60 + s de la caminata de 2 km (vacío si trotó)",
           "Y3": "Máximo de los tres intentos de prensión", "Y4": "Tiempo de sostén", "Y5": "Máximo de los tres intentos de sit-and-reach"}
    for comp in COMPONENTS:
        dic.append((f"{comp.key}_{comp.target}", comp.unit, f"{comp.name}. {how[comp.key]}"))
    dic += [("resultados_excluidos", "texto", "Resultados no utilizables y motivo"), ("alertas_repetibilidad", "n", "Medidas cuya diferencia entre lecturas pasa el umbral (se conservan)")]
    pd.DataFrame(dic, columns=["columna", "unidad", "definicion"]).to_csv(a.out / "03_diccionario_datos.csv", index=False, encoding="utf-8-sig")

    # ---------------- 04 registro de limpieza
    L = ["# Registro de limpieza y preparación de los datos", "", f"Generado: {dt.datetime.now():%Y-%m-%d %H:%M} · base: {a.dataset.name}", "",
         "## 1. Registros", f"- Incluidos en el dataset: **{len(df)}** ({df.id_participante.iloc[0]} a {df.id_participante.iloc[-1]}); {int((df.sexo == 'F').sum())} mujeres y {int((df.sexo == 'M').sum())} hombres.",
         f"- Pendientes de verificación (solo en datos crudos): **{0 if pend is None else len(pend)}**" + ("" if pend is None else f" ({', '.join(pend.id_participante)})."), ""]
    miss = missing_required(df)
    L += ["## 2. Completitud", "- Campos obligatorios vacíos: " + ("ninguno." if not miss else "; ".join(f"{k}: {', '.join(v)}" for k, v in miss.items())), ""]
    L += ["## 3. Identificadores y coherencia", "- Códigos repetidos: " + (", ".join(duplicated_ids(df)) or "ninguno."),
          f"- Filas con predictores idénticos: {int(df[EXTENDED_X + ['edad_anios', 'sexo_f']].round(1).duplicated().sum())}.",
          "- Coherencia interna (IMC y tiempos): " + ("; ".join(recompute_check(df)) or "sin observaciones."),
          "- Cintura mayor que cadera (se conserva, para revisión): " + (", ".join(df.id_participante[df.cintura_cm_prom > df.cadera_cm_prom].astype(str)) or "ninguno") + ".", ""]
    bad = []
    for col, (lo, hi) in read_validation_ranges(a.dataset).items():
        if col in df.columns:
            v = pd.to_numeric(df[col], errors="coerce")
            for i in df.index[((lo is not None) & (v < (lo if lo is not None else -np.inf))) | ((hi is not None) & (v > (hi if hi is not None else np.inf)))]:
                bad.append(f"{df.id_participante[i]} {col}={v[i]}")
    L += ["## 4. Rangos de plausibilidad (los de la propia base)", "- " + ("; ".join(bad) if bad else "Todos los valores están dentro de rango."), ""]
    L += ["## 5. Repetibilidad de las dos lecturas", "Umbrales: " + ", ".join(f"{m} {t}" for m, t in REPEATABILITY_THRESHOLDS.items()) + ".",
          f"- Pares sobre el umbral: {len(flags)} de {len(df) * len(MEASURES)}. Se marcan y se conservan.", "", "| Participante | Medida | Diferencia |", "|---|---|---|"]
    L += [f"| {r.id_participante} | {r.medida} | {r.diferencia:.1f} |" for r in flags.itertuples()]
    outl = []
    for c in EXTENDED_X + [comp.target for comp in COMPONENTS]:
        v = df[c].astype(float)
        z = (v - v.mean()) / v.std()
        outl += [f"{df.id_participante[i]} {c}={v[i]:g} (z={z[i]:+.1f})" for i in df.index[z.abs() > 3]]
    L += ["", "## 6. Valores atípicos (|z| > 3)", "- " + ("; ".join(outl) if outl else "Ninguno.") + (" Se conservan." if outl else ""), ""]
    L += ["## 7. Elegibilidad por componente"]
    for comp in COMPONENTS:
        r = elig.reasons[comp.key]
        L.append(f"- {comp.key} {comp.name}: {int(elig.masks[comp.key].sum())} utilizables" + (". Excluidos: " + "; ".join(f"{k} ({v})" for k, v in r.items()) if r else "."))
    L += ["", "## 8. Anomalías observadas (documentadas; no se excluye por ellas)", "", "| Lote | n | Talla idéntica en ambas lecturas | Valores distintos de días de entrenamiento | Correlación tiempo de caminata - FC final |", "|---|---|---|---|---|"]
    for name, g in df.groupby(df.id_participante.map(lote), sort=True):
        r = np.corrcoef(g.c2km_total_s.astype(float), g.c2km_fc_final_lpm.astype(float))[0, 1] if len(g) > 2 else np.nan
        L.append(f"| {name} | {len(g)} | {int((g.talla_cm_1 == g.talla_cm_2).sum())} | {g.dias_entreno_sem.nunique()} | {r:.2f} |")
    L += ["", "- Las relaciones entre algunas medidas (en especial la cintura) y las pruebas físicas son más fuertes que las descritas en la literatura; requieren validación externa.",
          "- P001: el seguimiento del PAR-Q+ se completó después de la sesión (desviación declarada).",
          "- P006 a P030: fichas completadas a partir de los registros acumulados de las sesiones.", ""]
    if a.correcciones and a.correcciones.exists():
        c = pd.read_csv(a.correcciones, encoding="utf-8-sig")
        L += ["## 9. Correcciones hechas a las fichas antes de cargarlas", "Según el evaluador, a partir del registro original.", "", "| Participante | Campo | Antes | Ahora |", "|---|---|---|---|"]
        L += [f"| {r.id_participante} | {r.campo} | {r.antes} | {r.ahora} |" for r in c.itertuples()]
        L.append("")
    L += ["## 10. Transformaciones", "- Promedio de las dos lecturas de cada medida corporal.", "- Mejor intento en prensión y sit-and-reach; caminata en segundos totales.",
          "- `sexo_f` = 1 (mujer) o 0 (hombre); IMC calculado.", "- No se imputa, no se escala en el archivo, no se eliminan atípicos."]
    (a.out / "04_registro_limpieza.md").write_text("\n".join(L), encoding="utf-8")
    print(f"incluidos: {len(df)} | pendientes: {0 if pend is None else len(pend)} | alertas de repetibilidad: {len(flags)} | atípicos: {len(outl)} | fuera de rango: {len(bad)}")
    for comp in COMPONENTS:
        print(f"  {comp.key}: {int(elig.masks[comp.key].sum())} utilizables")
    print("archivos en:", a.out)


if __name__ == "__main__":
    main()
