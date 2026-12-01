"""One of the transition criteria in ``illocutionary_lifecycles/analyzers/transition_analyzers``, registered as
``CustomAnalyzerCategoryConversationStateTransitionCriteria``. It reports that the conversation may leave its state
through one entry of the state's ``ConversationStateTransitionCriteria`` list when the one custom analyzer the state lists
returned, on this utterance, the choice written as that entry's ``Prompt``.

NOTE: This is an experimental feature. You will only need this to leave a state on what a custom analyzer found, during
an ongoing conversation session. Only use this feature if you are sure you need it, as
``illocutionary_lifecycles.core.system_state.system_state.SystemState.SetAnalyzerInstance`` explains.

It has the shape of ``CategoricalAnswerConversationStateTransitionCriteria``, which leaves a state on the option the
question checker recorded. Here the choice comes from a custom analyzer instead. A state that uses this criterion lists
exactly one custom analyzer in its ``Analyzers``, whose output schema has exactly one key, and that key holds a list of
fixed choices. Each entry that names this criterion writes one of those choices as its ``Prompt`` and has its own
``TargetConversationState``, so the conversation leaves the state through the entry whose choice the custom analyzer
returned. ``SystemState._CustomAnalyzerCategoryRefusal`` refuses any state that does not keep to this, when the state is
written and when a session starts, so a flow given at session start cannot use this criterion at all, because no custom
analyzer exists then.

The criterion makes no model call and writes nothing. It reads the custom analyzer's result from the pragmatic field
named p, then that analyzer's name, then State, which the refresher sets in the first pass of the same turn and which is
removed when another state is entered, so a choice never carries into the next state. When several entries report done,
the refresher takes the lowest-positioned of them, as for every transition criterion.
"""
from __future__ import annotations

from typing import Any, Callable

from illocutionary_lifecycles.analyzers.AnalyzerBase import AnalysisResult, register


AnalyzerType = "CustomAnalyzerCategoryConversationStateTransitionCriteria"


@register(AnalyzerType)
async def CustomAnalyzerCategoryTransitionAnalyzer(
    UserMemoryFace: Callable[..., Any],
    WindowFace: Callable[..., Any],
    PragmaticState: Any,
    WithinConversationStateOrdinal: int = -1,
) -> AnalysisResult:
    """Return an ``AnalysisResult`` whose value is a dict with the one key ``done``, true when the one custom analyzer
    the current state lists returned the choice written as the ``Prompt`` of the entry at
    ``WithinConversationStateOrdinal``, together with that position. The custom analyzer is the one name ending in
    ``CustomAnalyzer`` among the state's analyzers in ``pActiveAnalyzersState``, and its result is the pragmatic field
    named p, then that name, then State. A position outside the list, a state listing no custom analyzer or more than
    one, and a field that is missing all give a false ``done``. ``UserMemoryFace`` and ``WindowFace`` are accepted
    because every criterion is called with them and are not used.
    """
    CustomAnalyzerCategoryEntries = getattr(PragmaticState, "pConversationStateTransitionCriteriaListState", None)
    CustomAnalyzerCategoryChoice = ""
    if CustomAnalyzerCategoryEntries is not None and 0 <= WithinConversationStateOrdinal < len(CustomAnalyzerCategoryEntries):
        CustomAnalyzerCategoryChoice = str(
            (CustomAnalyzerCategoryEntries[WithinConversationStateOrdinal] or {}).get("Prompt") or "")
    CustomAnalyzerCategoryNames = [CustomAnalyzerCategoryName for CustomAnalyzerCategoryName
                                   in (getattr(PragmaticState, "pActiveAnalyzersState", None) or [])
                                   if str(CustomAnalyzerCategoryName).endswith("CustomAnalyzer")]
    CustomAnalyzerCategoryResult = None
    if len(CustomAnalyzerCategoryNames) == 1:
        CustomAnalyzerCategoryResult = getattr(PragmaticState, f"p{CustomAnalyzerCategoryNames[0]}State", None)
    done = (bool(CustomAnalyzerCategoryChoice) and isinstance(CustomAnalyzerCategoryResult, dict)
            and CustomAnalyzerCategoryChoice in CustomAnalyzerCategoryResult.values())
    return AnalysisResult(value={"done": done}, AnalyzerType=AnalyzerType,
                          WithinConversationStateOrdinal=WithinConversationStateOrdinal)
