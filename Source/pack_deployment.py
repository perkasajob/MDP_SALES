"""Build a clean deployment ZIP using only the Python standard library.

This is a deployment package, so it includes the private runtime and installed
packages even though Git ignores them. Credentials and operational data are
excluded by an explicit list of included root files and application folders.
"""
import argparse
import datetime as dt
import os
import pathlib
import uuid
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE_FOLDER = 'QuantumSalesV2'
ROOT_FILES = (
    'StartDashboard.cmd', 'RunConsole.cmd',
    'database.json', '.env.example', 'requirements.txt',
)
APPLICATION_FOLDERS = ('Source', 'runtime', 'vendor315')
EMPTY_DATA_FOLDERS = ('Output', 'Imports', 'Logs')
EXCLUDED_DIRECTORIES = {
    '__pycache__', '.git', '.svn', '.pytest_cache', '.mypy_cache', '.ruff_cache',
    '.venv', 'venv', '.idea', '.vscode',
}
EXCLUDED_SUFFIXES = {
    '.pyc', '.pyo', '.log', '.bak', '.tmp', '.temp', '.key', '.pem', '.p12', '.pfx',
    '.mdb', '.accdb', '.mde', '.accde', '.ldb', '.laccdb', '.sqlite', '.sqlite3',
}


def include_application_file(path):
    """Keep executable dependencies; exclude credentials, caches and local data."""
    name = path.name.lower()
    return not (
        name.startswith('.env') or name == 'dashboard_session.json'
        or name in ('thumbs.db', 'desktop.ini', '.ds_store')
        or path.suffix.lower() in EXCLUDED_SUFFIXES or name.endswith('~')
    )


def deployment_files():
    """Enumerate only approved folders; never follow links into other folders."""
    for name in ROOT_FILES:
        path = ROOT / name
        if not path.is_file():
            raise FileNotFoundError('Required deployment file is missing: ' + name)
        yield path
    for name in APPLICATION_FOLDERS:
        folder = ROOT / name
        if not folder.is_dir():
            raise FileNotFoundError('Required deployment folder is missing: ' + name)
        if folder.is_symlink() or folder.is_junction():
            raise ValueError('Deployment folders must be real folders: ' + name)
        for current, directories, filenames in os.walk(folder, followlinks=False):
            directories[:] = sorted(d for d in directories
                if d not in EXCLUDED_DIRECTORIES
                and not (pathlib.Path(current)/d).is_symlink()
                and not (pathlib.Path(current)/d).is_junction())
            for filename in sorted(filenames):
                path = pathlib.Path(current) / filename
                if path.is_file() and not path.is_symlink() and include_application_file(path):
                    yield path


def create_deployment_zip(output_folder):
    """Write a partial archive first, verify its manifest, then publish it."""
    files = list(deployment_files())  # Preflight before creating any archive.
    for required in ('runtime/python.exe', 'runtime/pythonw.exe',
                     'Source/application.py', 'Source/business_rules.json',
                     'vendor315/pymysql/__init__.py', 'vendor315/dotenv/__init__.py'):
        if ROOT / required not in files:
            raise FileNotFoundError('Required deployment component is missing: ' + required)
    output_folder = output_folder.resolve()
    output_folder.mkdir(parents=True, exist_ok=True)
    # Microseconds prevent two packages created in the same second colliding.
    stamp = dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    destination = output_folder / ('QuantumSalesV2_' + stamp + '.zip')
    partial = output_folder / ('.pack_' + uuid.uuid4().hex + '.tmp')
    try:
        with zipfile.ZipFile(partial, 'x', compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6, allowZip64=True) as archive:
            for path in files:
                relative = path.relative_to(ROOT).as_posix()
                archive.write(path, PACKAGE_FOLDER + '/' + relative)
            for folder in EMPTY_DATA_FOLDERS:
                archive.writestr(PACKAGE_FOLDER + '/' + folder + '/', b'')
        with zipfile.ZipFile(partial) as archive:
            entries = archive.namelist()
            if PACKAGE_FOLDER + '/.env' in entries:
                raise RuntimeError('Private .env must never be packaged.')
            invalid_member = archive.testzip()
            if invalid_member:
                raise RuntimeError('ZIP verification failed: ' + invalid_member)
        partial.rename(destination)
    except BaseException:
        # Only this invocation's known temporary file is removed; user files
        # and older deployment archives are never deleted or overwritten.
        partial.unlink(missing_ok=True)
        raise
    print('Deployment ZIP created: ' + str(destination), flush=True)
    print(f'{len(files)} files; {destination.stat().st_size / 1024 / 1024:.1f} MB')
    print('On the other PC: extract, copy .env.example to .env, enter credentials,')
    print('then run StartDashboard.cmd. No sales data or credentials are included.')
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=pathlib.Path, default=ROOT / 'dist')
    parser.add_argument('--no-pause', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    create_deployment_zip(args.output_dir)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('Packaging failed: ' + str(error))
        raise SystemExit(1)
