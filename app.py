# -*- coding: utf-8 -*-
"""
API web pour le solveur du programme de réunion.
Expose un endpoint POST /solve, protégé par une clé (header x-api-key).
"""

import os
from typing import Dict, List, Optional

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from teaching_solver import solve_teaching_schedule

app = FastAPI(title="Programme Reunion Scheduler API")

API_KEY = os.environ.get("API_KEY")


class Responsable(BaseModel):
    actif: bool
    eligible: List[str]


class LigneProgramme(BaseModel):
    id: int
    date: str
    sujet: str
    partie: str
    responsable_impose: Optional[str] = None


class SolveRequest(BaseModel):
    responsables: Dict[str, Responsable]
    indisponibilites: Dict[str, List[str]]
    programme: List[LigneProgramme]
    plafond_total: Optional[int] = None
    plafond_par_type: Optional[int] = None
    nb_semaines_consecutives: Optional[int] = None
    exiger_competence: Optional[int] = None
    time_limit_s: Optional[int] = None


@app.get("/")
def health_check():
    return {"status": "l'API tourne correctement"}


@app.post("/solve")
def solve(request: SolveRequest, x_api_key: str = Header(default=None)):
    if not API_KEY:
        raise HTTPException(status_code=500, detail="API_KEY n'est pas configurée côté serveur.")
    if x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Clé API invalide ou manquante.")

    kwargs = {}
    for champ in ["plafond_total", "plafond_par_type", "nb_semaines_consecutives",
                  "exiger_competence", "time_limit_s"]:
        valeur = getattr(request, champ)
        if valeur is not None:
            kwargs[champ] = valeur

    result = solve_teaching_schedule(
        {nom: r.dict() for nom, r in request.responsables.items()},
        request.indisponibilites,
        [ligne.dict() for ligne in request.programme],
        **kwargs,
    )
    return result
