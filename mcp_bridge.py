"""Minimal stdio MCP transport for the explicit local desktop grant."""
import json
import sys
import os
from mcp_broker import Client
from release_info import VERSION as RELEASE_VERSION

VERSION="2025-11-25"
SOURCES=["local","archive","phone","notes","audio","health","bill"]
base={"first":{"type":"string","format":"date"},"last":{"type":"string","format":"date"},
      "sources":{"type":"array","items":{"enum":SOURCES},"minItems":1,"uniqueItems":True},
      "limit":{"type":"integer","minimum":1,"maximum":20},
      "cursor":{"type":["string","null"]}}
def tool(name,description,props,required):
    return {"name":name,"description":description,
            "inputSchema":{"type":"object","properties":props,"required":required,"additionalProperties":False},
            "annotations":{"readOnlyHint":True,"destructiveHint":False,"openWorldHint":False}}
TOOLS=[
tool("search_memory","Search explicitly authorized local source snippets.",dict(base,query={"type":"string","maxLength":240}),["first","last","sources","query"]),
tool("get_timeline","Read authorized timeline with clipped non-overlapping totals.",base,["first","last","sources"]),
tool("get_source","Recheck a session reference and return a bounded excerpt.",{"ref":{"type":"string"}},["ref"])]
PROJECT_TOOL=tool("get_project_review","Read the explicitly granted project's verified evidence and history. The project is fixed by the desktop grant.",
                  base,["first","last","sources"])
COMPARISON_TOOL=tool("get_project_comparison","Read two complete consecutive Monday-to-Sunday weeks for the separately granted project.",base,["first","last","sources"])
OPEN_ITEMS_TOOL=tool("get_project_open_items","Read as-of open items for a separately granted project and two weeks; use the session item_ref to page its authorized versions.",dict(base,item_ref={"type":["string","null"],"maxLength":128}),["first","last","sources"])

def emit(value):
    sys.stdout.buffer.write(json.dumps(value,ensure_ascii=False,separators=(",",":")).encode("utf-8")+b"\n")
    sys.stdout.buffer.flush()

def serve(client):
    initialized=False
    ready=False
    while True:
        line=sys.stdin.buffer.readline(65537)
        if not line:return 0
        if len(line)>65536:return 2
        try:
            req=json.loads(line)
            if not isinstance(req,dict) or req.get("jsonrpc")!="2.0":raise ValueError()
        except (ValueError,TypeError):
            emit({"jsonrpc":"2.0","id":None,"error":{"code":-32700,"message":"Invalid request"}})
            continue
        method=req.get("method")
        ident=req.get("id")
        if "id" not in req:
            if initialized and method=="notifications/initialized":ready=True
            continue
        response={"jsonrpc":"2.0","id":ident}
        try:
            if method=="initialize" and not initialized:
                initialized=True
                response["result"]={"protocolVersion":VERSION,"capabilities":{"tools":{"listChanged":False}},
                                    "serverInfo":{"name":"LifeTrace","version":RELEASE_VERSION}}
            elif method=="ping":
                response["result"]={}
            elif ready and method=="tools/list":
                try:
                    profile=client.call("_tool_profile",{})
                    response["result"]={"tools":[*TOOLS]+([PROJECT_TOOL] if profile.get("project_review") is True else [])+([COMPARISON_TOOL] if profile.get("project_comparison") is True else [])+([OPEN_ITEMS_TOOL] if profile.get("project_open_items") is True else [])}
                except ValueError as exc:
                    # An authorized older broker has no profile command. It
                    # supports only the original three tools; never infer an
                    # extension when the session or transport is unavailable.
                    if str(exc)=="UNKNOWN_TOOL":
                        response["result"]={"tools":TOOLS}
                    else:
                        return 2
                except Exception:
                    return 2
            elif ready and method=="tools/call":
                params=req.get("params",{})
                try:
                    name=params["name"]
                    if name not in {x["name"] for x in (*TOOLS,PROJECT_TOOL,COMPARISON_TOOL,OPEN_ITEMS_TOOL)}:raise ValueError("UNKNOWN_TOOL")
                    value=client.call(name,params.get("arguments",{}))
                    response["result"]={"content":[{"type":"text","text":json.dumps(value,ensure_ascii=False)}],
                                        "structuredContent":value}
                except Exception as exc:
                    # Error strings from broker are fixed codes. OS exceptions may contain paths.
                    error=str(exc) if isinstance(exc,ValueError) and str(exc).isascii() and str(exc).replace("_","").isalpha() else "ACCESS_UNAVAILABLE"
                    response["result"]={"isError":True,"content":[{"type":"text","text":error}]}
            else:
                response["error"]={"code":-32601,"message":"Method unavailable"}
        except (TypeError,ValueError,KeyError):
            response["error"]={"code":-32602,"message":"Invalid arguments"}
        emit(response)

def main():
    if sys.argv[1:]==["--self-test"]:
        assert len(TOOLS)==3 and PROJECT_TOOL["name"]=="get_project_review" and VERSION=="2025-11-25"
        return 0
    if len(sys.argv)!=2:return 2
    try:client=Client(sys.argv[1],os.environ.pop("LIFETRACE_MCP_TOKEN",""))
    except Exception:return 2
    try:return serve(client)
    finally:client.close()
if __name__=="__main__":sys.exit(main())
