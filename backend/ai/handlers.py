"""Job handlers of backend/ai that run on the NAS (`backend.core.runner` loads `HANDLERS`).

`suggest_people` and `suggest_groups` run here. The model jobs run in the worker program
(`backend/ai/worker/`), which reports its results through the API; the API stores them with
`backend.ai.store`.
"""

from backend.ai.suggest import suggest_groups, suggest_people
from backend.core.jobs import Handler

HANDLERS: dict[str, Handler] = {"suggest_people": suggest_people, "suggest_groups": suggest_groups}
