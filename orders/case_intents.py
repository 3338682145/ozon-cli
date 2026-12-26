"""Closed local response intents; evidence prose is never returned."""

PHRASES = {
    'quality_registered': '已登记质量问题，待人工核查。',
    'logistics_check': '已登记物流核查请求，待人工核查。',
    'manual_review': '已登记人工审核请求，待人工核查。',
}


def response_evidence(evidence):
    if not isinstance(evidence, dict):
        raise ValueError('evidence 必须为对象')
    points = evidence.get('response_points', [])
    if not isinstance(points, list) or any(not isinstance(p, str) for p in points):
        raise ValueError('evidence.response_points 必须为标准业务意图列表')
    aliases = {phrase: intent for intent, phrase in PHRASES.items()}
    intents = []
    for point in points:
        intent = point if point in PHRASES else aliases.get(point)
        if intent is None:
            raise ValueError('evidence.response_points 含非白名单业务意图')
        intents.append(intent)
    phrases = [PHRASES[intent] for intent in intents]
    return {'response_points': phrases}, (
        '\n'.join(f'{i+1}. {phrase}' for i, phrase in enumerate(phrases))
        if phrases else None
    )
