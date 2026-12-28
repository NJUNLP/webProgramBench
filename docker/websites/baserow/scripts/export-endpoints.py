"""Export live Django REST Framework route registrations, including hidden schemas."""
import contextlib
import datetime
import json
import sys

with contextlib.redirect_stdout(sys.stderr):
    import django
    django.setup()
    from django.urls import URLPattern, URLResolver, get_resolver
    from rest_framework.schemas.generators import EndpointEnumerator, is_api_view

    class RuntimeEndpoints(EndpointEnumerator):
        def should_include_endpoint(self, path, callback):
            # Schema visibility is documentation policy, not runtime availability.
            return is_api_view(callback)

    from drf_spectacular.generators import SchemaGenerator
    generator = SchemaGenerator()
    enumerator = RuntimeEndpoints()
    endpoints = []
    for path, method, callback in enumerator.get_api_endpoints():
        cls = callback.cls
        schema_excluded = getattr(callback, 'initkwargs', {}).get('schema', getattr(cls, 'schema', True)) is None
        if not schema_excluded:
            view = generator.create_view(callback, method)
            view.schema.method = method
            schema_excluded = view.schema.is_excluded()
        endpoints.append({
            'path': path, 'methods': [method],
            'view_class': cls.__module__ + '.' + cls.__qualname__,
            'schema_excluded': schema_excluded,
            'actions': getattr(callback, 'actions', None),
            'url_name': getattr(callback, 'url_name', None),
        })

    # MCP's HTTP transport is registered by the ASGI router, outside Django.
    from baserow.core.mcp import get_baserow_mcp_server
    from starlette.routing import Mount, Route
    for route in get_baserow_mcp_server().sse_app().routes:
        if isinstance(route, Route):
            methods = sorted(set(route.methods) - {'HEAD', 'OPTIONS'})
            handler = route.endpoint
            path = route.path
        elif isinstance(route, Mount):
            handler = route.app
            assert handler.__name__ == 'handle_post_message'
            # This transport publishes POST messages; its implementation and an
            # actual initialize/tools/list/tools/call exchange are audited.
            methods = ['POST']
            path = route.path + '/'
        else:
            raise RuntimeError('Unknown MCP ASGI route')
        endpoints.append({'path':path, 'methods':methods,
                          'view_class':handler.__module__+'.'+handler.__qualname__,
                          'actions':None, 'url_name':route.name, 'transport':'MCP SSE'})

    non_api = []
    def walk(patterns, prefix=''):
        for pattern in patterns:
            route = prefix + str(pattern.pattern)
            if isinstance(pattern, URLResolver):
                walk(pattern.url_patterns, route)
            elif isinstance(pattern, URLPattern) and not is_api_view(pattern.callback):
                callback = pattern.callback
                name = callback.__module__ + '.' + callback.__qualname__
                if name not in ('baserow.config.urls.old_deprecated_health_check', 'baserow.api.health.urls.public_health_check'):
                    raise RuntimeError('Unclassified non-DRF HTTP callback: '+name+' '+route)
                non_api.append({'pattern': route, 'callback': name, 'reason': 'Static deployment health check; not a business API.'})
    walk(get_resolver().url_patterns)

endpoints.sort(key=lambda e: (e['path'], e['methods'], e['view_class']))
json.dump({'version':1, 'created':datetime.datetime.now(datetime.timezone.utc).isoformat(),
           'website':'baserow','source':'DRF EndpointEnumerator with schema visibility independent of routing',
           'excluded_non_api_routes':non_api, 'endpoints':endpoints},sys.stdout,indent=2)
print()
