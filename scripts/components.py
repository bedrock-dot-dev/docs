import json, re
from functools import cache
from pathlib import Path
from urllib.parse import unquote

from util import MinecraftVersion

# Page, behavior pack directory, definition key and schema directory
SOURCES = (
  ('item', 'items', 'minecraft:item', 'item'),
  ('blocks', 'blocks', 'minecraft:block', 'block_components'),
  ('entities', 'entities', 'minecraft:entity', 'entity'),
)

def warn(message):
  print(f'::warning::{message}')

def read(path):
  # Vanilla files may have comments and trailing commas. Strings are matched
  # first, so a URL or a comma inside one is kept.
  text = path.read_text(encoding='utf-8-sig')
  for extra in (r'//[^\n]*|/\*.*?\*/', r',(?=\s*[}\]])'):
    text = re.sub(r'("(?:\\.|[^"\\])*")|' + extra, lambda m: m[1] or '', text, flags=re.S)
  try:
    return json.loads(text)
  except json.JSONDecodeError as error:
    warn(f'Unable to read {path}: {error}')
    return {}

# Experimental formats have names that are not numbers
def is_numbered(name):
  return re.fullmatch(r'[\d.]+', name)

# The files get renamed, so look for the one that lists the most components
def find_registry(folder, version):
  def count(path):
    return sum(name.startswith('minecraft:') for name in read(path).get('properties', {}))

  versions = [MinecraftVersion(path.name) for path in folder.glob('*') if is_numbered(path.name)]
  for found in sorted((entry for entry in versions if entry <= version), reverse=True):
    registry = max(sorted((folder / str(found)).glob('*.json')), key=count, default=None)
    if registry and count(registry):
      return registry
  raise FileNotFoundError(f'No component list in {folder}')

def bundle(registry):
  load = cache(read)
  names, definitions = {}, {}

  def find(source, ref):
    file, _, pointer = ref.partition('#')
    path = (source.parent / unquote(file)).resolve() if file else source
    schema = load(path)
    for key in pointer.split('/')[1:]:
      schema = schema[key]
    return path, pointer, schema

  def refer(source, ref):
    path, pointer, schema = find(source, ref)
    if (path, pointer) not in names:
      title = name = schema.get('title', path.stem)
      count = 1
      while name in definitions:
        count += 1
        name = f'{title} {count}'
      names[path, pointer] = name
      definitions[name] = {}
      definitions[name] = copy(path, schema)
    return '#/definitions/' + names[path, pointer]

  def copy(source, value):
    if isinstance(value, list):
      return [copy(source, item) for item in value]
    if not isinstance(value, dict):
      return value
    return {key: refer(source, item) if key == '$ref' else copy(source, item)
            for key, item in value.items() if key not in ('definitions', '$id', '$schema')}

  return {**copy(registry, load(registry)), 'definitions': definitions}

def vanilla(folder, key):
  result = {}
  for path in sorted(folder.glob('*.json')):
    source = read(path)
    data = source.get(key, {})
    owner = data.get('description', {}).get('identifier')
    if not owner:
      continue
    version = source['format_version']
    version = MinecraftVersion(version if is_numbered(version) else '0')
    groups = [entry.get('components', {}) for entry in (data, *data.get('permutations', []))]
    for group in (*groups, *data.get('component_groups', {}).values()):
      for name, value in group.items():
        entry = result.setdefault(name, {'used_by': set(), 'fields': set()})
        entry['used_by'].add(owner)
        if isinstance(value, dict):
          entry['fields'].update(value)
        # Prefer the newest format, then the most fields, then the longest. If
        # they are all too long for the page, use the shortest.
        count = len(value) if isinstance(value, dict) else 0
        size = len(json.dumps(value, indent=2))
        fits = size <= 1024
        rank = (count > 0, value not in ({}, []), fits, *((version, count, count and size) if fits else (-size,)))
        if rank > entry.get('rank', ()):
          entry['rank'] = rank
          entry['example'] = {'identifier': owner, 'value': value}
  if not result:
    raise FileNotFoundError(f'No components in {folder}')
  for entry in result.values():
    entry.pop('rank', None)
    entry.update(used_by=sorted(entry['used_by']), fields=sorted(entry['fields']))
  return result

def entity_files(source):
  files = {}
  for path in sorted((source / 'behavior_pack/entities').glob('*.json')):
    owner = read(path).get('minecraft:entity', {}).get('description', {}).get('identifier')
    if owner:
      files[owner] = path.relative_to(source).as_posix()
  return files

def save(path, data):
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + '\n', encoding='utf-8')

def save_components(source: Path, destination: Path, version: MinecraftVersion):
  for page, folder, key, schemas in SOURCES:
    results = {
      'component_schemas': lambda: bundle(find_registry(source / 'metadata/json_schemas/server' / schemas, version)),
      'vanilla_components': lambda: vanilla(source / 'behavior_pack' / folder, key),
    }
    for name, build in results.items():
      # The docs can be published without this data
      try:
        save(destination / name / f'{page}.json', build())
      except Exception as error:
        warn(f'No {name} saved for {page}: {error!r}')
