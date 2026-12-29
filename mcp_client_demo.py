"""Official MCP Python SDK, real stdio subprocess. Uses a user-issued session."""
import asyncio,os,sys,json
from mcp_broker import api
api()
from mcp import Client,StdioServerParameters

async def main():
    name,first,last=sys.argv[1:]
    exe=os.environ.get('LIFETRACE_MCP_TEST_EXE')
    params=StdioServerParameters(command=exe or sys.executable,args=[name] if exe else ['mcp_bridge.py',name],env={
        "LIFETRACE_MCP_TOKEN":os.environ["LIFETRACE_MCP_TOKEN"],
        "PYTHONPATH":os.environ.get("PYTHONPATH","")})
    async with Client(params,mode="legacy") as c:
        assert c.protocol_version=='2025-11-25'
        tools=await c.list_tools()
        assert {t.name for t in tools.tools}=={"search_memory","get_timeline","get_source"}
        result=await c.call_tool("get_timeline",{"first":first,"last":last,"sources":["local","notes"]})
        data=result.structured_content
        assert data
        ref=data["records"][0]["ref"]
        assert (await c.call_tool("get_source",{"ref":ref})).structured_content
        assert (await c.call_tool('search_memory',{'first':first,'last':last,'sources':['notes'],'query':'meeting'})).structured_content
        print(json.dumps(data))
if __name__=="__main__":asyncio.run(main())
