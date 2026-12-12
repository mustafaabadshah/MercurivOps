import ast,hashlib,importlib.metadata,json,subprocess
from pathlib import Path
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext,build_governed_tools
from langchain_core.utils.function_calling import convert_to_openai_tool

root=Path.cwd(); out=root/'artifacts/product-reset'; out.mkdir(exist_ok=True)
paths=['foundation/app.py','foundation/store.py','foundation/agent_runtime/runtime.py','foundation/agent_runtime/tool_adapter.py']
stats={}
for name in paths:
 p=root/name; tree=ast.parse(p.read_text(encoding='utf-8-sig'))
 stats[name]={'lines':len(p.read_text().splitlines()),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'classes':len([n for n in ast.walk(tree) if isinstance(n,ast.ClassDef)])}
source=ast.parse((root/'foundation/app.py').read_text())
stats['foundation/app.py']['literal_route_declarations']=sum(1 for n in ast.walk(source) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr in ('get','post','put','delete','patch') and n.args and isinstance(n.args[0],ast.Constant) and isinstance(n.args[0].value,str) and n.args[0].value.startswith('/') and isinstance(n.func.value,ast.Name) and n.func.value.id in ('app','router'))
tools=build_governed_tools(ToolRuntimeContext(workspace_id='p0-synthetic',actor_id='p0-synthetic',actor_role='owner'))
schemas=[convert_to_openai_tool(t) for t in tools.values()]
stats['tool_disclosure']={'context':'No repository, project, callbacks or connectors. Definitions only; no model or tool invoked.','registered_tools':len(tools),'serialized_schema_bytes_utf8':len(json.dumps(schemas,ensure_ascii=False).encode()),'names':list(tools),'authorization':'Exposed definitions do not imply permission or successful invocation.','actual_provider_call_schema_bytes':'NOT_RUN'}
stats['versions']={p:importlib.metadata.version(p) for p in ('deepagents','langgraph','langgraph-checkpoint','langgraph-checkpoint-postgres','SQLAlchemy','alembic','psycopg','PyJWT')}
stats['frontend_pages']=[p.relative_to(root).as_posix() for p in (root/'apps/web/app').rglob('page.tsx')]
stats['v3_modules']=len(list((root/'foundation/v3').glob('*.py')))
stats['baseline']=subprocess.check_output(['git','-c','safe.directory=E:/MM Office/MercurivOps','rev-parse','HEAD'],text=True).strip()
(out/'source-measurements.json').write_text(json.dumps(stats,indent=2)+'\n')
print(json.dumps({k:v for k,v in stats.items() if k!='tool_disclosure'},indent=2))
print('Static tool definitions:',len(tools),'; serialized bytes:',stats['tool_disclosure']['serialized_schema_bytes_utf8'])
