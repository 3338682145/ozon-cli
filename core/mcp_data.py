"""Shape adaptation only; no transport, credentials, or fixture fallback."""
from copy import deepcopy


def normalize(data):
    if not isinstance(data, dict) or not isinstance(data.get('products'), list):
        raise ValueError('invalid read adapter result')
    result = deepcopy(data)
    for product in result['products']:
        raw = product.get('raw', {})
        for source, target in (('model_info', 'model_info'), ('statuses', 'status')):
            if source in raw:
                product[target] = deepcopy(raw[source])
        if 'images' in raw:
            product['media'] = {'images': deepcopy(raw['images'])}
            for key in ('primary_image', 'color_image', 'images360'):
                if key in raw:
                    product['media'][key] = deepcopy(raw[key])
        attributes = product.get('attributes')
        if isinstance(attributes, dict):
            attributes = attributes.get('attributes')
        if isinstance(attributes, list):
            product['attributes'] = deepcopy(attributes)
            attrs = {}
            for attr in attributes:
                if not isinstance(attr, dict) or 'id' not in attr:
                    continue
                values = attr.get('values', [])
                if isinstance(values, list):
                    values = [v.get('value', v) if isinstance(v, dict) else v for v in values]
                attrs[str(attr['id'])] = values
            product['attrs'] = attrs
        product['observed_at'] = result.get('observed_at')
        product['source'] = {'kind': 'mcp', 'sources': deepcopy(result.get('sources', {}))}
    return result
