# src/rhosocial/agentplane/surfaces/base.py

"""Track-neutral surface notes.

The concrete protocols are defined per track because their ``wrap``/``observe``
methods differ in sync/async shape. This module exists so shared constants and
documentation can sit next to the implementations without importing either.
"""

#: Feature order contract: ``features[0]`` is outermost (enters first, exits last).
ORDER = "outermost-first"
