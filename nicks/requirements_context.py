"""Lossless rendered views of frozen requirements; never edit the stored originals."""
from __future__ import annotations

from copy import deepcopy
import json

from . import dev, intake

NOTE = ('Context references name another location in this prompt containing the same exact value. '
        'They retain the obligation at both locations. Approved specification documents are validated JSON '
        'views; SHA256 identifies the unchanged original UTF-8 bytes retained in the frozen record.\n')


def document(record, request=None):
    if not isinstance(record, dict) or not isinstance(record.get('text'), str):
        raise dev.DevError('approved specification record is invalid')
    raw = record['text'].encode('utf-8')
    if intake.digest(raw) != record.get('sha256'):
        raise dev.DevError('approved specification identity mismatch')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise dev.DevError('approved specification document is invalid')
    intake.validate_spec(value, value.get('original_request') if request is None else request)
    return value


def approved(plan):
    detail = plan.get('detail') or {}
    accepted = detail.get('intake')
    if accepted:
        if accepted.get('status') not in (None, 'accepted'):
            raise dev.DevError('requirements intake has not been approved')
        return {'text': intake.specification(dict(accepted, status='accepted'), plan['request']),
                'sha256': accepted['spec_id']}
    inherited = detail.get('approved_specification')
    if inherited is not None:
        document(inherited)
        return deepcopy(inherited)
    contract = detail.get('rework') or {}
    record = (contract.get('original_requirements') or {}).get('approved_specification')
    if record is not None:
        document(record, contract.get('original_request'))
        return deepcopy(record)
    return None


class Renderer:
    def __init__(self):
        self.strings = {}
        self.values = {}

    def text(self, value, location):
        # References should save bytes. Short names/IDs keep their local spelling.
        previous = self.strings.get(value)
        ref = '[Same exact text as ' + previous + ']' if previous else ''
        if previous and len(ref.encode()) < len(value.encode()):
            return ref
        if len(value) >= 80:
            self.strings.setdefault(value, location)
        return value

    def json(self, value, location):
        def visit(item, path):
            if isinstance(item, str):
                return self.text(item, path)
            if isinstance(item, (dict, list)):
                original = json.dumps(item, sort_keys=True, ensure_ascii=False)
                previous = self.values.get(original)
                ref = {'same_exact_value_as': previous}
                if previous and len(json.dumps(ref).encode()) < len(original.encode()):
                    return ref
                if len(original) >= 80:
                    self.values.setdefault(original, path)
            if isinstance(item, list):
                return [visit(v, f'{path}[{i}]') for i, v in enumerate(item)]
            if isinstance(item, dict):
                result = {}
                # Persisted contracts are sorted by save(); render identically
                # before and after that round-trip, including reference targets.
                for key, child in sorted(item.items()):
                    if key == 'approved_specification' and child is not None:
                        child = {'sha256': child['sha256'], 'document': document(child)}
                    result[key] = visit(child, path + '.' + key)
                return result
            return item
        return json.dumps(visit(value, location), indent=2, ensure_ascii=False)


def frozen_view(frozen, contract):
    """Recognize only the exact engine-generated envelope, never arbitrary prose."""
    from .rework import delivery_request
    result = deepcopy(frozen)
    request = result.get('request')
    if request and request == delivery_request(contract):
        result['request'] = {'generated_delivery_request_from': 'rework contract',
                             'original_utf8_sha256': intake.digest(request.encode())}
    return result


def original_request(plan):
    from . import rework
    contract = (plan.get('detail') or {}).get('rework')
    request = plan.get('request') or ''
    if contract and request == rework.delivery_request(contract):
        return contract['original_request']
    return request


def plan_context(plan, renderer):
    from . import rework
    contract = (plan.get('detail') or {}).get('rework')
    accepted = approved(plan)  # Validate even when the inherited record is rendered by the contract.
    request = original_request(plan)
    parts = ['Original user requirements (verbatim):\n' + renderer.text(request, 'original user requirements')]
    if accepted and (not contract or (plan.get('detail') or {}).get('intake')):
        parts += ['Approved feature specification SHA256: ' + accepted['sha256'],
                  renderer.json({'approved_specification': accepted}, 'approved requirements')]
    if contract:
        parts.append(rework.brief(contract, renderer=renderer))
    return '\n'.join(parts)


def planning_context(plan):
    """Validated context for fresh planning/competition calls; no inferred approvals."""
    accepted = approved(plan)
    if not accepted and not (plan.get('detail') or {}).get('rework'):
        return plan['request']
    return (NOTE + 'Approved requirements are binding. Assumptions remain unresolved, not requirements; '
            'suggestions, unsupported claims and proposed implementations do not add obligations.\n'
            + plan_context(plan, Renderer()))


def binding_texts(plan):
    """Quote sources, kept separate so a quote cannot bridge unrelated fields."""
    texts = [original_request(plan)]
    record = approved(plan)
    if record:
        spec = document(record)
        texts.extend(item for key in intake.FIELDS if key != 'assumptions' for item in spec[key])
    return texts
