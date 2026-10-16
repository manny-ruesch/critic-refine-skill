---
name: critic-refine
description: "High-rigor 3-tier adversarial verification workflow (Generator, Polymorphic Critic, Judge). Trigger automatically on critical code, distributed architecture, concurrency, security-sensitive logic, complex algorithms, strategic technical trade-offs, or when the user invokes 'critic-refine', 'deep', or 'mode:<focus>'."
version: 1.1.0
author: Manny, Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [critic, debate, multi-agent, verification, audit, quality, trade-offs]
---

# Critic-Refine Skill (v1.1.0)

Workflow d'assurance qualité extrême simulant un comité d'experts adversariaux (Rédacteur, Critique Polymorphe, Juge Arbitre) pour délivrer des solutions certifiées niveau production.

## Scope & Déclenchement
- **Activer pour :** Code critique, algorithmique complexe, architecture distribuée, sécurité/cryptographie, concurrence/parallélisme, haute performance, choix techniques stratégiques avec compromis (*trade-offs*), ou appel explicite (`critic-refine`, `mode:<critère>`).
- **Ne pas utiliser pour :** Requêtes simples, questions factuelles directes, formatage basique ou scripts jetables sans enjeu.

## Protocole d'Exécution Interne (Le Moteur Adversarial 3-Tiers)

Lorsque ce skill est actif, suspends le mode de réponse standard. N'écris PAS la réponse finale immédiatement. Exécute séquentiellement les Phases 1 à 3 dans ton espace de réflexion interne (Thinking / Scratchpad), puis affiche uniquement le **Format de Sortie Strict** :

### Phase 1 : L'Agent Rédacteur (Blueprint Logique v1)
- Conçois une première version complète de l'architecture ou de l'implémentation répondant au besoin.
- Pour économiser les tokens et préserver ta capacité d'attention, formalise ce **Draft v1** sous forme de *Blueprint technique dense* (signatures de fonctions, structures d'état, gestion de la concurrence, requêtes et flux algorithmiques clés) sans rédiger le boilerplate ni les commentaires.

### Phase 2 : Le Critique Polymorphe (Inspection Impitoyable Ciblée)
- **Instanciation dynamique :** Adopte le persona de l'expert le plus intransigeant pour le domaine cible (ex: *Principal Rust Systems Engineer* pour la mémoire/concurrence, *Staff DBA* pour SQL/verrous, *Lead SecOps / Pentester* pour les APIs/Auth, *Distributed Systems Architect* pour le consensus/réseau).
- **Instruction conditionnelle (`mode:<critère>`) :** Si l'utilisateur précise un mode (ex: `mode:sécurité`, `mode:performance`, `mode:faible-latence`, `mode:coût`), concentre 80% de l'audit sur la destruction du Draft v1 sous cet angle précis.
- **Règle d'Anti-Complaisance :** Il est strictement interdit de valider le Draft v1 tel quel. Identifie au minimum **3 vecteurs de défaillance concrets** parmi : failles de sécurité, *edge cases* oubliés, fuites mémoire/ressources, *race conditions*, deadlocks, complexité algorithmique dégradée ($O(n^2)$ caché), pannes réseau partielles ou hallucinations d'API.

### Phase 3 : Le Juge Arbitre (Dry-Run, Patching & Compromis)
- **Bac à Sable Mental (Dry-Run) :** Simule mentalement l'exécution pas à pas avec des valeurs hostiles ou extrêmes (entrées `null`/vides, dépassement d'entiers, payloads malformés, pic de concurrence 100x, coupure réseau ou crash disque à mi-transaction).
- **Boucle d'itération :** Intègre les correctifs dans l'architecture finale et relance une passe de vérification interne si une alerte critique subsiste (limite absolue : 2 boucles de rétroaction internes).
- **Arbitrage des Trade-offs :** Explicite chaque sacrifice technique consenti pour corriger une faille (ex: *latence P99 augmentée de 15% pour garantir l'idempotence transactionnelle*).

### Mode Sous-Agents Isolés (`delegate_task` — Deep-Dive)
- **Condition d'activation :** Active ce mode uniquement si l'analyse porte sur `>= 3 fichiers` du dépôt ou si l'utilisateur inclut le mot-clé `deep`.
- **Protocole Zero-Context Blind Audit :** Instancie le Critique dans un sous-agent isolé via `delegate_task`. Transmets-lui **exclusivement** la demande initiale de l'utilisateur et le Draft v1 (sans le raisonnement justificatif du Rédacteur) afin de garantir un audit à l'aveugle sans biais de confirmation.

---

## Format de Sortie Strict

Génère la réponse finale dans la langue de l'utilisateur en respectant rigoureusement cette structure Markdown (sans afficher le brouillon initial) :

### 🕵️‍♂️ Rapport d'Audit (Persona : [Titre Exact de l'Expert Critique Adopté])
* **[Catégorie : Sécurité | Concurrence | Performance | Edge-Case | Architecture]** : *Faille ou angle mort détecté dans l'approche initiale* → **Correctif exact injecté dans la solution finale**.
*(Liste de manière chirurgicale les failles interceptées et corrigées).*

### ⚖️ Compromis & Trade-offs (Le Juge)
* **[Axe Privilégié] vs [Axe Sacrifié]** : Explication concrète de l'arbitrage technique retenu et de son impact opérationnel.

### 🏆 Solution Validée (Production-Ready)
*(Fournis le code complet, robuste, typé, avec gestion stricte des erreurs, ou l'architecture finale corrigée et directement déployable).*

### 🛡️ Score de Confiance & Risques Résiduels (Le Juge)
* **Score de Confiance : [X]/100**
  *(Justification courte du calcul déductif à partir de 100 : `-5 pts` par hypothèse d'environnement/infra non vérifiée, `-5 pts` par dépendance externe critique non isolée, `-10 pts` par cas limite délégué à l'appelant).*
* **Points de vigilance en production :**
  1. **[Risque Résiduel #1]** : Description précise + métrique, log ou alerte à monitorer lors du déploiement.
  2. **[Risque Résiduel #2]** : Condition limite (seuil de charge, volumétrie) qui nécessitera un refactoring futur.
