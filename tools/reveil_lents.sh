#!/usr/bin/env bash
# reveil_lents.sh — Relance les cadences lentes que le planificateur a oubliées.
#
# Relevé du 29/12/2026 : le cron « 1h » n'est honoré que 5 fois par jour au lieu de
# 24, et le cron « 6h » laisse des trous de 9 à 15 heures. Les options crypto, le
# suivi des taux ou les introductions en Bourse affichaient donc jusqu'à 6 heures de
# retard sous une étiquette « toutes les heures ».
#
# La cadence « 10min » ne dépend plus du planificateur (elle demande elle-même sa
# suite). Elle appelle ce script après chaque passage : si la dernière exécution
# d'une cadence lente a dépassé son délai, elle en demande une. On ne va JAMAIS plus
# vite que la cadence annoncée, et une exécution encore en cours n'est pas doublée.
#
# Ne tombe jamais en erreur : un réveil manqué sera retenté dix minutes plus tard.

set -u

# cadence:délai minimal en minutes, un peu sous l'heure ronde pour compenser le pas
# de dix minutes auquel ce script est appelé.
for couple in "1h:55" "6h:350"; do
  cadence="${couple%%:*}"; delai="${couple##*:}"
  ligne="$(gh run list --workflow "collect-$cadence.yml" --limit 1 \
           --json createdAt,status --jq '.[0] | .createdAt + " " + .status' 2>/dev/null)"
  cree="${ligne%% *}"; etat="${ligne##* }"
  if [ -z "$cree" ]; then echo "réveil $cadence : relevé illisible, on attend"; continue; fi
  debut="$(date -d "$cree" +%s 2>/dev/null)" || { echo "réveil $cadence : date illisible"; continue; }
  age=$(( ( $(date +%s) - debut ) / 60 ))
  if [ "$etat" != "completed" ]; then
    echo "réveil $cadence : déjà en cours ($etat, $age min)"
  elif [ "$age" -lt "$delai" ]; then
    echo "réveil $cadence : dernière exécution il y a $age min, rien à faire"
  elif gh workflow run "collect-$cadence.yml" --ref "${GITHUB_REF_NAME:-main}"; then
    echo "réveil $cadence : demandé (dernière exécution il y a $age min)"
  else
    echo "::warning::réveil $cadence refusé"
  fi
done
exit 0
