from wcs_cli import current_settings
from wcs_resource_manager.workspace import Workspace


def database_configuration(directory):
    """Read the website adapter's native Compose database declaration."""
    with Workspace(directory, current_settings(), readonly=True) as workspace:
        with workspace.operation(shared=True):
            models = workspace.capture()
            service = models.get('website', {}).get('services', {}).get('database', {})
            environment = service.get('environment', {})
            if {'POSTGRES_DB', 'POSTGRES_USER', 'POSTGRES_PASSWORD'} <= environment.keys():
                return {'host': 'database', 'port': 5432, 'name': environment['POSTGRES_DB'],
                        'user': environment['POSTGRES_USER'], 'password': environment['POSTGRES_PASSWORD']}
            for prefix in ('MARIADB', 'MYSQL'):
                if {prefix + '_' + key for key in ('DATABASE', 'USER', 'PASSWORD')} <= environment.keys():
                    return {'driver': 'mysql+pymysql', 'host': 'database', 'port': 3306,
                            'name': environment[prefix + '_DATABASE'],
                            'user': environment[prefix + '_USER'], 'password': environment[prefix + '_PASSWORD']}
            return None
