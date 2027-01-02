# MCP - Model Context Protocol

You can add an **MCP server** to your **FastAPI** application.

## What is MCP?

The Model Context Protocol (MCP) lets AI applications discover and use **tools** provided by a server.

For example, if you have an online store, you can turn a Python function that checks your stock into a tool.

An AI assistant (like Codex/ChatGPT or Claude) could call that tool to answer a question like "Do we have a plumbus in stock?"

## Install FastAPI with MCP support

Install **FastAPI** with the `mcp` extra to include FastMCP.

<div class="termy">

```console
$ uv add "fastapi[standard,mcp]"

---> 100%
```

## Create an MCP server

Create a file `main.py` with the following code.

`app.mcp()` creates a **FastMCP** server at `/mcp`.

The decorator `@mcp.tool` makes `get_stock` available as a tool. FastMCP uses the function's docstring and type annotations to tell clients what the tool does and what arguments it takes.

## Try it out

Run your app as usual.

<div class="termy">

```console
$ uv run fastapi dev
```

Connect an MCP client to `http://127.0.0.1:8000/mcp` using **Streamable HTTP**.

You can try it with the FastMCP CLI. Open another terminal in the same directory and list the available tools.

<div class="termy">

```console
$ uv run fastmcp list http://127.0.0.1:8000/mcp

Tools (1)

  get_stock(item: str) -> int
    Get the number of units of an item in stock.
```

Now call `get_stock` with `item=plumbus`.

<div class="termy">

```console
$ uv run fastmcp call http://127.0.0.1:8000/mcp get_stock item=plumbus

{
  "result": 5
}
```

## Use the same function in your API

For simple functions that don't use dependencies, you can use the same function as an MCP tool and a *path operation function*.

In this example, we add `@app.get()` to `get_stock` and change the path of the MCP server with `app.mcp("/assistant")`.

Now you can open http://127.0.0.1:8000/items/plumbus/stock in your browser and see `5`.

To call the tool from your MCP client, use the new URL `http://127.0.0.1:8000/assistant`.

The *path operation* appears in the interactive API docs. MCP clients discover the tool directly from the MCP server.

## Dependencies and authentication

By default, anyone who can reach the MCP server can call its tools.

FastAPI dependencies, including global dependencies, **don't apply to MCP tools**. For example, requiring authentication for `GET /items/{item}/stock` with a FastAPI dependency still leaves the `get_stock` tool open to MCP clients.

If you declare a parameter with only FastAPI's `Depends()`, FastMCP could expose it as an argument that the MCP client can provide. For example, this could happen with a dependency that gets the current user.

To protect your MCP server, pass a FastMCP authentication provider when you create it with `app.mcp(auth=...)`.

### Use the same dependency function

FastMCP has its own `Depends()`. You can import it as `MCPDepends` and use it together with FastAPI's `Depends()` in the same `Annotated` type.

For example, you can get the inventory for your store from a dependency called `get_inventory()`.

When you call the *path operation*, FastAPI uses `Depends(get_inventory)`. When you call the tool, FastMCP uses `MCPDepends(get_inventory)`.

In both cases, the client only provides `item`. The return value of `get_inventory()` goes into the `stock` parameter.

If your dependency has sub-dependencies, make sure both FastAPI and FastMCP can resolve them too.

## Learn more

You can use the server returned by `app.mcp()` to add other MCP features, like **resources** and **prompts**. Learn more in the FastMCP documentation.

## Deploy your app

You can deploy your **FastAPI** app, including its MCP server, just like any other FastAPI app.

If you deploy your app on a public domain, set `FASTAPI_PUBLIC_URL` to your app's public URL, for example, `https://api.example.com`. This lets FastMCP accept requests for that host.

If you deploy to FastAPI Cloud, `FASTAPI_PUBLIC_URL` is set automatically for you.
