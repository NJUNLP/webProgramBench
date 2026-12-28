"""Workspace dashboard lifecycle with the common output contract."""

from pathlib import Path
from wcs_cli import Parser, add_output_argument, emit, run_cli
from wcs_exp.results import document
from . import __version__
from . import service


def human(result, console):
    console.print(f"WCS Dashboard · {result['status']}")
    for error in result['errors']:
        console.print(error['message'], markup=False)
    data = result['data'] or {}
    if data.get('running'):
        console.print(f"URL: {data['url']}\nWorkspace: {data['directory']}\nPID: {data['pid']}\nLog: {data['log']}", markup=False)
    elif result['command'] == 'down' and result['status'] == 'ok':
        console.print('Dashboard stopped.' if data['stopped'] else 'No Dashboard running for this workspace.')


def main(argv=None):
    parser = Parser(prog='wcs-dashboard')
    parser.add_argument('--version', action='version', version=__version__)
    add_output_argument(parser, global_option=True)
    commands = parser.add_subparsers(required=True)
    serve = commands.add_parser('serve', help='Start the current workspace Dashboard in the background')
    serve.set_defaults(command_id='serve')
    serve.add_argument('--host', default='127.0.0.1')
    serve.add_argument('--port', type=int, default=2332)
    add_output_argument(serve)
    down = commands.add_parser('down', help='Stop the current workspace Dashboard')
    down.set_defaults(command_id='down')
    add_output_argument(down)

    def execute(args):
        try:
            if args.command_id == 'serve':
                data = service.start(Path.cwd(), host=args.host, port=args.port)
                emit('progress', phase='ready', url=data['url'], directory=data['directory'], pid=data['pid'])
            else:
                data = service.down(Path.cwd())
            return document(args.command_id, 'ok', data), 0
        except (service.ServiceError, OSError, ValueError) as exc:
            return document(args.command_id, 'error', getattr(exc, 'data', None), errors=[{
                'code': getattr(exc, 'code', 'dashboard_failed'), 'message': str(exc)}]), 1

    return run_cli(argv, parser=parser, execute=execute, document=document, human=human)
