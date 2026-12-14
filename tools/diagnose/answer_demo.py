"""Run the trial answer validator on the approved demo folder with a strictly local provider."""
from types import SimpleNamespace


def local_only(event, args):
    if event == "socket.connect" and args[1][0] not in ("127.0.0.1", "::1"):
        raise RuntimeError("not_local")


async def validate(groups):
    from app import api
    from tools.diagnose import quality
    from tools.diagnose.corpus import MemoryIndex, attach, local_provider

    provider = local_provider()
    items = quality.examples(groups["allow_unknown"])
    prompts = [item.direct() for item in items]
    for item in items:
        if oral := item.paraphrase():
            prompts.append(oral)
            if anchor := item.anchored(oral):
                prompts.append(anchor)
    for pair in quality.similar_pairs(items):
        prompts.extend(f"{item.title}，先看哪儿？" for item in pair)
    prompts.extend(quality.OUTSIDE)

    stats = {}
    for gate, docs in groups.items():
        state = SimpleNamespace()
        index = MemoryIndex(docs, provider)
        attach(state, index, provider)
        # Only select the new answer-validation branch. The embedded chat and vector
        # providers remain LocalPreview and the index stays in this process.
        state.local_preview = False
        state.llm_trial = True
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        rows = []
        for text in prompts:
            ans = await api.answer_question(api.ChatQuestion(question=text), request)
            result = quality.audit(ans, index, text)
            rows.append(dict(result, state=quality.STATE[ans.status]))
        stats[gate] = quality.summarize(rows)
    return stats
