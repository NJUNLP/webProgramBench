import contextlib
import json
import sys
with contextlib.redirect_stdout(sys.stderr):
    import django
    django.setup()
    from django.urls import get_resolver, URLResolver
    from rest_framework.schemas.generators import EndpointEnumerator, is_api_view
    from baserow.core.mcp import get_baserow_mcp_server
    from starlette.routing import Route, Mount
    normalizer=EndpointEnumerator()
    result=[]
    seen=set()
    def walk(patterns,prefix=''):
        for pattern in patterns:
            path=prefix+str(pattern.pattern)
            if isinstance(pattern,URLResolver):walk(pattern.url_patterns,path);continue
            c=pattern.callback
            if not is_api_view(c):continue
            path=normalizer.get_path_from_regex(path)
            cls=c.cls
            if hasattr(c,'actions'):
                methods=[m.upper() for m,action in c.actions.items() if hasattr(cls,action)]
            else:
                methods=cls(**getattr(c,'initkwargs',{})).allowed_methods
            for method in sorted(set(methods)-{'HEAD','OPTIONS'}):
                if (path,method) in seen:continue
                seen.add((path,method))
                result.append({'path':path,'methods':[method],'view_class':cls.__module__+'.'+cls.__qualname__})
    walk(get_resolver().url_patterns)
    for route in get_baserow_mcp_server().sse_app().routes:
        if isinstance(route,Route):path=route.path;handler=route.endpoint;methods=sorted(route.methods-{'HEAD','OPTIONS'})
        elif isinstance(route,Mount):path=route.path+'/';handler=route.app;methods=['POST'];assert handler.__name__=='handle_post_message'
        else:raise AssertionError(type(route))
        result.append({'path':path,'methods':methods,'view_class':handler.__module__+'.'+handler.__qualname__})
print(json.dumps(result))
