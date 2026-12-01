"""Validación entre grupos de registro: cada grupo se deja fuera, el ganador se elige solo con los demás y se predice el ausente.
Además calcula los controles de calidad por grupo. Escribe salida/propios/extra/grupos.json.
Uso (desde ml/):  python -m capstone_ml.group_analysis"""
import json
import sys
import warnings
from pathlib import Path

import numpy as np

warnings.filterwarnings("ignore")
sys.stdout.reconfigure(encoding="utf-8")
from .config import COMPONENTS, DEFAULT_DATASET, FEATURE_SETS
from .data import load_sessions
from .modeling import MODEL_NAMES, make_model, metrics, participant_folds

df = load_sessions(DEFAULT_DATASET)
df = df[df["sexo_f"].notna()].reset_index(drop=True)
num = df["id_participante"].astype(str).map(lambda s: int(s[1:])).to_numpy()
BINS = [(1, 5), (6, 30), (31, 60), (61, 67), (68, 75), (76, 94), (95, 97)]
names = [f"P{a:03d}–P{b:03d}" for a, b in BINS]
lot = np.array([next(n for (a, b), n in zip(BINS, names) if a <= k <= b) for k in num])
ids = df["id_participante"].astype(str).to_numpy()


def inner(X, y, g, m):
    p = np.full(len(y), np.nan)
    for tr, te in participant_folds(g, 5, 11):
        mod = make_model(m, 11).fit(X.iloc[tr], y[tr])
        p[te] = mod.predict(X.iloc[te])
    return float(np.mean(np.abs(p - y)))


out = {"grupos": names, "n": {n: int((lot == n).sum()) for n in names}, "comp": {}, "calidad": {}}
for c in COMPONENTS:
    y = df[c.target].to_numpy(float)
    P = {k: np.full(len(y), np.nan) for k in ("win", "base", "mean")}
    for n in names:
        te, tr = np.where(lot == n)[0], np.where(lot != n)[0]
        sc = {}
        for fs in FEATURE_SETS:
            for mn in MODEL_NAMES:
                sc[(fs, mn)] = inner(df[FEATURE_SETS[fs]].iloc[tr].reset_index(drop=True), y[tr], ids[tr], mn)
        fs, mn = min(sc, key=sc.get)
        P["win"][te] = make_model(mn, 1).fit(df[FEATURE_SETS[fs]].iloc[tr], y[tr]).predict(df[FEATURE_SETS[fs]].iloc[te])
        P["base"][te] = make_model("lineal", 1).fit(df[FEATURE_SETS["basica"]].iloc[tr], y[tr]).predict(df[FEATURE_SETS["basica"]].iloc[te])
        P["mean"][te] = y[tr].mean()
    sd = float(np.std(y, ddof=1))
    r = {k: {m: float(v) for m, v in metrics(y, P[k]).items()} for k in P}
    r["sd"] = sd
    r["cumple"] = bool(r["win"]["mae"] < r["base"]["mae"] and r["win"]["rmse"] < r["base"]["rmse"] and r["win"]["r2"] > r["base"]["r2"] and r["win"]["mae"] < r["mean"]["mae"])
    r["por_grupo"] = {n: {k: float(np.mean(np.abs(P[k] - y)[lot == n])) for k in P} for n in names}
    out["comp"][c.key] = r
    print(c.key, "MAE", round(r["win"]["mae"], 2), "R2", round(r["win"]["r2"], 2), "MAE/DE", round(r["win"]["mae"] / sd, 2), "cumple", r["cumple"],
          "|", " ".join(f"{n[:4]}:{r['por_grupo'][n]['win'] / sd:.2f}" for n in names), flush=True)

hr, t = df["c2km_fc_final_lpm"].astype(float).to_numpy(), df["c2km_total_s"].astype(float).to_numpy()
for n in names:
    m = lot == n
    A = np.vstack([t[m], np.ones(m.sum())]).T
    coef = np.linalg.lstsq(A, hr[m], rcond=None)[0] if m.sum() > 2 else None
    out["calidad"][n] = {
        "n": int(m.sum()),
        "error_fc": float(np.mean(np.abs(A @ coef - hr[m]))) if coef is not None else None,
        "talla_igual": int((df.talla_cm_1[m] == df.talla_cm_2[m]).sum()),
        "dias_distintos": int(df.dias_entreno_sem[m].nunique()),
    }
    print(n, out["calidad"][n])
Path("salida/propios/extra/grupos.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
