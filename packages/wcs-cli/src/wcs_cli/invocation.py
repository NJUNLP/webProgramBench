"""In-process command invocation for non-terminal adapters."""

from .events import event_scope
from .output import UsageError
from .settings import SettingsError, invocation_settings


def invoke(args, *, execute, document, settings, source, observer=None, started=None):
    """Execute once with an explicit immutable context and the CLI result contract."""
    command = args.command_id
    with event_scope(source, observer) as publisher:
        if started is None:
            publisher.emit('wcs.command.started', {'command': command})
        else:
            publisher.subject = 'urn:wcs:command:' + started['id']
            publisher.publish(started)
        token = invocation_settings.set(settings)
        try:
            try:
                result, code = execute(args)
            except (UsageError, SettingsError) as exc:
                code = 2 if isinstance(exc, UsageError) else 1
                result = document(command, 'error', None, errors=[{
                    'code': getattr(exc, 'code', 'usage_error'), 'message': str(exc)}])
            except Exception as exc:
                code = 1
                result = document(command, 'error', None, errors=[{
                    'code': getattr(exc, 'code', 'operation_failed'), 'message': str(exc)}])
            publisher.emit('wcs.command.finished', {'exit_code': code, 'result': result})
            return result, code
        finally:
            invocation_settings.reset(token)
