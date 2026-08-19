# -*- coding: utf-8 -*-
"""
Moteur d'affectation des enseignants pour le programme de réunion.
Recherche de FAISABILITÉ uniquement (aucune fonction objectif) : le solveur
s'arrête dès qu'il trouve une affectation qui respecte toutes les règles.

Entrée :
  responsables: {"Nom": {"actif": bool, "eligible": ["PRESIDENCE", "DIVERS", ...]}, ...}
  indisponibilites: {"Nom": ["2026-09-10", ...], ...}
  programme: [
      {"id": 0, "date": "2026-09-10", "sujet": "presidence", "partie": "PRESIDENCE",
       "responsable_impose": None},
      {"id": 4, "date": "2026-09-10", "sujet": "discussion campagne", "partie": "DIVERS",
       "responsable_impose": "Kevin KAMDEM"},
      ...
  ]

Règles appliquées :
  1. Chaque activité (ligne de programme) est affectée à exactement une personne
     (sauf ligne forcée via responsable_impose, conservée telle quelle sans vérification).
  2. Une personne a au plus une activité par jour.
  3. Sur toute la période, le nombre total d'activités d'une personne ne dépasse pas
     plafond_total (forçages inclus).
  3bis. Le nombre d'activités d'UN MEME type pour une personne ne dépasse pas
     plafond_par_type (forçages inclus).
  4. (optionnelle, exiger_competence=1) Chaque personne active doit effectuer au
     moins une fois chaque type de tâche pour lequel elle est compétente ET qui
     apparaît dans le programme. Mettre exiger_competence=0 pour désactiver.
  5. Une personne ne peut pas avoir d'activités sur nb_semaines_consecutives + 1
     dates consécutives du programme (ex : NB=1 -> pas 2 semaines de suite).
     Les "semaines" sont les dates distinctes du programme, triées chronologiquement.

Sortie (succès) :
  {"status": "ok",
   "affectations": [{"id":0,"date":...,"sujet":...,"partie":...,"responsable":...}, ...],
   "stats": {"Nom": {"total": n, "PRESIDENCE": n1, "JOYAUX": n2, ...}, ...}}

Sortie (échec) :
  {"status": "infeasible"|"error", "message": "..."}
"""

from collections import defaultdict
from ortools.sat.python import cp_model


# ============================================================
# CONFIGURATION
# ============================================================

PLAFOND_TOTAL_DEFAUT = 10             # nombre max d'activités par personne sur la période
PLAFOND_PAR_TYPE_DEFAUT = 5           # nombre max d'activités d'UN MEME type par personne
NB_SEMAINES_CONSECUTIVES_DEFAUT = 1   # NB=1 -> pas d'activité 2 semaines de suite
EXIGER_COMPETENCE_DEFAUT = 0          # 1 = règle 4 active (au moins 1 fois par type maîtrisé), 0 = désactivée
DEFAULT_TIME_LIMIT_S = 60


def _validate(responsables, indisponibilites, programme):
    errors = []
    if not responsables:
        errors.append("La liste des responsables est vide.")
    if not programme:
        errors.append("Le programme est vide.")
    noms_valides = set(responsables.keys())
    for nom in indisponibilites:
        if nom not in noms_valides:
            errors.append(f"'{nom}' apparaît dans indisponibilites mais pas dans responsables.")
    for row in programme:
        resp = row.get("responsable_impose")
        if resp and resp not in noms_valides:
            errors.append(f"Le responsable imposé '{resp}' (ligne id={row.get('id')}) n'existe pas.")

    dates_programme = {row["date"] for row in programme}
    dates_indisponibilites = {
        date for dates in indisponibilites.values() for date in dates
    }
    dates_orphelines = sorted(dates_indisponibilites - dates_programme)
    if dates_orphelines:
        errors.append(
            "Ces dates apparaissent dans indisponibilites mais ne correspondent à "
            "aucune ligne du programme (vérifier une éventuelle erreur de saisie) : "
            + ", ".join(dates_orphelines)
        )

    return errors


def solve_teaching_schedule(responsables, indisponibilites, programme,
                             plafond_total=PLAFOND_TOTAL_DEFAUT,
                             plafond_par_type=PLAFOND_PAR_TYPE_DEFAUT,
                             nb_semaines_consecutives=NB_SEMAINES_CONSECUTIVES_DEFAUT,
                             exiger_competence=EXIGER_COMPETENCE_DEFAUT,
                             time_limit_s=DEFAULT_TIME_LIMIT_S):

    errors = _validate(responsables, indisponibilites, programme)
    if errors:
        return {"status": "error", "message": " / ".join(errors)}

    actifs = {n for n, info in responsables.items() if info.get("actif")}
    eligibilite = {n: set(info.get("eligible", [])) for n, info in responsables.items()}
    indispo = {n: set(indisponibilites.get(n, [])) for n in responsables}
    types_programme = {row["partie"] for row in programme}

    model = cp_model.CpModel()

    # --- Candidats par ligne non forcée ---
    candidats_par_ligne = {}
    lignes_sans_candidat = []
    for row in programme:
        if row.get("responsable_impose"):
            continue
        candidats = [
            n for n in actifs
            if row["partie"] in eligibilite.get(n, set())
            and row["date"] not in indispo.get(n, set())
        ]
        if not candidats:
            lignes_sans_candidat.append(row)
        else:
            candidats_par_ligne[row["id"]] = candidats

    if lignes_sans_candidat:
        details = "; ".join(
            f"'{row['sujet']}' ({row['partie']}) le {row['date']}"
            for row in lignes_sans_candidat
        )
        return {
            "status": "infeasible",
            "message": f"Aucun responsable actif, éligible et disponible pour "
                       f"{len(lignes_sans_candidat)} activité(s) : {details}."
        }

    # --- Variables de décision ---
    assign = {}
    for row in programme:
        rid = row["id"]
        if rid in candidats_par_ligne:
            for nom in candidats_par_ligne[rid]:
                assign[(rid, nom)] = model.NewBoolVar(f"assign_{rid}_{nom}")

    # --- Règle 1 : chaque ligne non forcée reçoit exactement 1 responsable ---
    for row in programme:
        rid = row["id"]
        if rid in candidats_par_ligne:
            model.Add(sum(assign[(rid, nom)] for nom in candidats_par_ligne[rid]) == 1)

    def indicateur(row, nom):
        """Renvoie soit un entier (0/1) si la ligne est forcée, soit la variable de décision."""
        rid = row["id"]
        if row.get("responsable_impose"):
            return 1 if row["responsable_impose"] == nom else 0
        return assign.get((rid, nom), 0)

    def ajouter_contrainte_au_plus_1(termes):
        """Ajoute sum(termes) <= 1, en séparant les termes constants des variables."""
        termes_vars = [t for t in termes if not isinstance(t, int)]
        constante = sum(t for t in termes if isinstance(t, int))
        if termes_vars:
            model.Add(sum(termes_vars) + constante <= 1)
        # Si tout est constant (forçages multiples), rien à faire : conforme à
        # "aucune vérification" sur les lignes forcées.

    # --- Règle 2 : au plus une activité par jour et par personne ---
    lignes_par_date = defaultdict(list)
    for row in programme:
        lignes_par_date[row["date"]].append(row)

    for rows_du_jour in lignes_par_date.values():
        for nom in actifs:
            ajouter_contrainte_au_plus_1([indicateur(row, nom) for row in rows_du_jour])

    # --- Règle 5 : pas d'activité sur NB+1 "semaines" (dates distinctes) consécutives ---
    dates_uniques = sorted(lignes_par_date.keys())
    taille_fenetre = nb_semaines_consecutives + 1
    if taille_fenetre >= 2:
        for nom in actifs:
            for depart in range(len(dates_uniques) - taille_fenetre + 1):
                dates_fenetre = set(dates_uniques[depart:depart + taille_fenetre])
                rows_fenetre = [r for r in programme if r["date"] in dates_fenetre]
                ajouter_contrainte_au_plus_1([indicateur(row, nom) for row in rows_fenetre])

    # --- Règle 3 : plafond total (forçages inclus) ---
    variables_par_personne = {}  # nom -> (liste_variables, nb_forcages)
    for nom in actifs:
        forced_count = sum(1 for row in programme if row.get("responsable_impose") == nom)
        variables_nom = [
            assign[(row["id"], nom)] for row in programme
            if row["id"] in candidats_par_ligne and nom in candidats_par_ligne[row["id"]]
        ]
        variables_par_personne[nom] = (variables_nom, forced_count)
        if variables_nom:
            plafond_restant = max(0, plafond_total - forced_count)
            model.Add(sum(variables_nom) <= plafond_restant)

    # --- Règle 3bis : plafond du nombre d'activités d'UN MEME type par personne ---
    for nom in actifs:
        for type_ in types_programme:
            forced_type_count = sum(
                1 for row in programme
                if row.get("responsable_impose") == nom and row["partie"] == type_
            )
            variables_type = [
                assign[(row["id"], nom)] for row in programme
                if row["partie"] == type_
                and row["id"] in candidats_par_ligne
                and nom in candidats_par_ligne[row["id"]]
            ]
            if variables_type:
                plafond_type_restant = max(0, plafond_par_type - forced_type_count)
                model.Add(sum(variables_type) <= plafond_type_restant)

    # --- Règle 4 (optionnelle) : au moins 1 fois chaque type de compétence détenu ---
    if exiger_competence:
        for nom in actifs:
            types_a_couvrir = eligibilite.get(nom, set()) & types_programme
            for type_ in types_a_couvrir:
                rows_du_type = [r for r in programme if r["partie"] == type_]
                termes = [indicateur(row, nom) for row in rows_du_type]
                termes_vars = [t for t in termes if not isinstance(t, int)]
                constante = sum(t for t in termes if isinstance(t, int))
                if constante >= 1:
                    continue  # déjà satisfaite par un forçage
                if termes_vars:
                    model.Add(sum(termes_vars) + constante >= 1)
                else:
                    # Aucune ligne de ce type ne peut lui être attribuée (déjà toutes
                    # forcées à d'autres personnes) : contrainte impossible à satisfaire.
                    return {
                        "status": "infeasible",
                        "message": f"'{nom}' doit faire au moins une activité de type '{type_}' "
                                   f"mais aucune ligne de ce type ne peut lui être attribuée "
                                   f"(toutes déjà forcées à quelqu'un d'autre)."
                    }

    # --- Résolution (aucune fonction objectif : simple recherche de faisabilité) ---
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_s
    solver.parameters.log_search_progress = False
    status = solver.Solve(model)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {
            "status": "infeasible",
            "message": "Aucune solution ne respecte toutes les contraintes. "
                       "Essayez d'assouplir le plafond, l'espacement (NB), les "
                       "indisponibilités, ou les forçages."
        }

    affectations = []
    types_tries = sorted(types_programme)
    stats = {nom: {"total": 0, **{t: 0 for t in types_tries}} for nom in actifs}

    for row in programme:
        rid = row["id"]
        if row.get("responsable_impose"):
            nom = row["responsable_impose"]
        else:
            nom = next(n for n in candidats_par_ligne[rid] if solver.Value(assign[(rid, n)]) == 1)
        if nom in stats:
            stats[nom]["total"] += 1
            stats[nom][row["partie"]] = stats[nom].get(row["partie"], 0) + 1
        affectations.append({
            "id": rid, "date": row["date"], "sujet": row["sujet"],
            "partie": row["partie"], "responsable": nom
        })

    return {"status": "ok", "affectations": affectations, "stats": stats}
