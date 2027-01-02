# Lifespan Dependencies

Use `Depends(your_dependency, scope="lifespan")` to create a resource once at startup and share it across requests. This is a **lifespan dependency**. Its value stays available throughout the application's **lifespan**, from startup to shutdown.

You can write the dependency with `def` or `async def`. If the resource needs no cleanup, `return` it. Otherwise, `yield` it and put the cleanup after `yield`. FastAPI runs that cleanup at shutdown.

Some use cases include:

* Database connection pools.
* HTTP clients.
* Machine Learning models.

## Share an HTTP client across requests

Suppose you want an update checker to read the latest FastAPI version and users to be able to read what changed. You can serve the version as JSON at `/version` and the release notes as text at `/release-notes`. Both need the latest release from GitHub. Sharing one HTTP client lets them reuse open connections to GitHub.

Install the HTTP client with `uv add httpx2`. Save this example as `main.py` and run `uv run fastapi dev`.

Open `/version` to see the latest version, then `/release-notes` to read about that release.

### Choose what runs at startup

`Depends(github_client, scope="lifespan")` tells FastAPI to call `github_client()` once at startup. The `async with` block opens the client, and `yield` makes it available to requests. At shutdown the block exits and closes the client. If you run multiple worker processes, each worker has its own client.

A lifespan dependency can itself depend on other lifespan dependencies. Here, `github_client()` needs the GitHub API URL, so it declares `github_api_url` with `scope="lifespan"` too. FastAPI gets the URL first and passes it to `github_client()`.

Both *path operations* declare `get_latest_release()` through `ReleaseDep`. This regular dependency uses the shared client to fetch the release on each request, so a newly published version appears without restarting the app.

To test both routes with a known release, see Testing Lifespan Dependencies.

### Run a dependency for the whole application

Sometimes you want to run a task at startup even if no endpoint needs its return value. For example, the SQL tutorial registers the function that creates the tables as an application dependency.

```Python
app = FastAPI(dependencies=[Depends(create_db_and_tables, scope="lifespan")])
```

FastAPI creates the tables before serving requests. If the task also needs cleanup, it can use `yield` the same way as `github_client()`.

For database access, you can share an engine or connection pool across requests. Give each request its own database session so it can commit or roll back its own transaction.

## Included routers and mounted applications

Routes you add with `app.include_router()` belong to the main application. Even if only one of those routes uses a lifespan dependency, FastAPI initializes it when the application starts.

A mounted sub-application has its own lifespan. Starting the main application runs only the main application's lifespan.

## Use a lifespan context manager

For startup and shutdown logic in FastAPI, it's recommended to use lifespan dependencies as explained above. They let your *path operations* and other dependencies use the resources you create at startup through `Depends()`.

FastAPI also supports Starlette's lower-level lifespan interface. If you already have a lifespan handler, or a library provides one, you can pass that function directly to `FastAPI(lifespan=...)`. In the example below, `@asynccontextmanager` lets you write the handler as an async function with `yield`.

In this example, the code before `yield` makes the model available to `/predict`. The code after `yield` clears the models when the app shuts down.

To convert this example to a lifespan dependency, remove `@asynccontextmanager` and the unused `app` parameter. Then register the function as an application dependency.

## Alternative Events (deprecated)

The `@app.on_event("startup")` and `@app.on_event("shutdown")` decorators are deprecated. To move setup and cleanup from two event handlers into one lifespan dependency, put setup before `yield` and cleanup after it. If you pass a `lifespan` handler to `FastAPI()`, FastAPI skips the deprecated event handlers.

## Technical Details

Application startup and shutdown are part of the ASGI Lifespan Protocol. You can also read more about lifespan handlers in Starlette.
