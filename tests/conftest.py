"""Offline test harness: stubs the on-box connectors.core module and loads the connector as a package.

The connector sources import ``connectors.core.connector`` (present only on a
FortiSOAR appliance). The stub below gives the same names so the handlers run
in-process, with pyfsr real and the client mocked at the boundary.
"""

import importlib
import logging
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ConnectorError(Exception):
    pass


class Connector:
    pass


def _install_stub():
    if 'connectors.core.connector' in sys.modules:
        return
    connectors = types.ModuleType('connectors')
    core = types.ModuleType('connectors.core')
    module = types.ModuleType('connectors.core.connector')
    module.Connector = Connector
    module.ConnectorError = ConnectorError
    module.get_logger = lambda name: logging.getLogger(name)
    connectors.core = core
    core.connector = module
    sys.modules['connectors'] = connectors
    sys.modules['connectors.core'] = core
    sys.modules['connectors.core.connector'] = module


def _load_package():
    _install_stub()
    pkg = types.ModuleType('fsr_admin_ops')
    pkg.__path__ = [str(ROOT)]
    sys.modules['fsr_admin_ops'] = pkg
    return importlib.import_module('fsr_admin_ops')


_load_package()
