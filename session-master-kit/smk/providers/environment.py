"""Environment of a provider run: state folders, the owner of a state folder and the path rules that go with them."""

from smk.providers.registry import DEFAULT_PROVIDER, project_dirs, provider, providers


# ---- Environment helpers: the project and state folders and the configuration live in smk.project; the names stay here for callers and plugins ----
from smk.project import config as _project_config  # noqa: E402
from smk.project import folders as _project_folders  # noqa: E402
from smk.project import record as _project_record  # noqa: E402

_default_host = provider(DEFAULT_PROVIDER)
_project_folders.register_hosts(project_dirs(), tuple(k for p in providers() for k in p.PROJECT_DIR_ENVS), tuple(k for p in providers() for k in p.MASTER_DIR_ENVS),
                                tuple(k for p in providers() for k in p.RAG_DIR_ENVS),
                                _default_host.PROJECT_DIRS[0] if _default_host is not None and _default_host.PROJECT_DIRS else "")
env_project_dir = _project_folders.env_project_dir
is_home_or_parent = _project_folders.is_home_or_parent
find_project = _project_folders.find_project
env_state_dir = _project_folders.env_state_dir
env_rag_dir = _project_folders.env_rag_dir
project_dir = _project_folders.project_dir
OWNER_FILE = _project_folders.OWNER_FILE
MACHINE_FOLDER = _project_folders.MACHINE_FOLDER
project_id = _project_folders.project_id
temp_folder = _project_folders.temp_folder
state_root = _project_folders.state_root
state_owner = _project_folders.state_owner
state_dir = _project_folders.state_dir
claim_state_dir = _project_folders.claim_state_dir
main_checkout = _project_folders.main_checkout
shared_state_warning = _project_folders.shared_state_warning
path_inside = _project_folders.path_inside
CONFIG_NAMES = _project_config.CONFIG_NAMES
Json5Error = _project_config.Json5Error
json5_loads = _project_config.json5_loads
json5_load = _project_config.json5_load
config_file = _project_config.config_file
default_project_dir = _project_config.default_project_dir
config_paths = _project_config.config_paths
load_config = _project_config.load_config
store_project_name = _project_config.store_project_name
home_project_name = _project_record.home_name
configured_project_name = _project_record.configured_name
project_registry = _project_record.registry_of
