---
render_macros: false
---

# Templates

You can use any template engine you want with **FastAPI**.

A common choice is Jinja2, the same one used by Flask and other tools.

There are utilities to configure it easily that you can use directly in your **FastAPI** application (provided by Starlette).

## Install dependencies

Add `jinja2` to your project:

<div class="termy">

```console
$ uv add jinja2

---> 100%
```

## Using `Jinja2Templates`

* Import `Jinja2Templates`.
* Create a `templates` object that you can reuse later.
* Declare a `Request` parameter in the *path operation* that will return a template.
* Use the `templates` you created to render and return a `TemplateResponse`, pass the name of the template, the request object, and a "context" dictionary with key-value pairs to be used inside of the Jinja2 template.

Before FastAPI 0.108.0, Starlette 0.29.0, the `name` was the first parameter.

Also, before that, in previous versions, the `request` object was passed as part of the key-value pairs in the context for Jinja2.

By declaring `response_class=HTMLResponse` the docs UI will be able to know that the response will be HTML.

You could also use `from starlette.templating import Jinja2Templates`.

**FastAPI** provides the same `starlette.templating` as `fastapi.templating` just as a convenience for you, the developer. But most of the available responses come directly from Starlette. The same with `Request` and `StaticFiles`.

## Writing templates

Then you can write a template at `templates/item.html` with, for example:

```jinja hl_lines="7"

```

### Template Context Values

In the HTML that contains:

```jinja
Item ID: {{ id }}
```

...it will show the `id` taken from the "context" `dict` you passed:

```Python
{"id": id}
```

For example, with an ID of `42`, this would render:

```html
Item ID: 42
```

### Template `url_for` Arguments

You can also use `url_for()` inside of the template, it takes as arguments the same arguments that would be used by your *path operation function*.

So, the section with:

```jinja
<a href="{{ url_for('read_item', id=id) }}">
```

...will generate a link to the same URL that would be handled by the *path operation function* `read_item(id=id)`.

`url_for()` returns an absolute URL, including the scheme and host, based on the current request.

For example, if your application is served at `https://example.com`, with an ID of `42`, this would render:

```html
<a href="https://example.com/items/42">
```

### URL paths in templates

For links to the same site, you can use the `.path` attribute to get only the URL path, for example, in `templates/item_path.html`:

```jinja hl_lines="4 7"

```

Pass the template's name to `TemplateResponse`:

With the same example, the item link would render:

```html
<a href="/items/42">
```

The leading `/` makes this path relative to the root of the current site.

The `.path` attribute excludes the scheme, host, query parameters, and fragment. Use the full URL for links to another host.

If your application is behind a proxy, configure forwarded headers and `root_path` as described in Behind a Proxy.

## Templates and static files

You can also use `url_for()` inside of the template, and use it, for example, with the `StaticFiles` you mounted with the `name="static"`.

```jinja hl_lines="4"

```

In this example, it would link to a CSS file at `static/styles.css` with:

```CSS hl_lines="4"

```

And because you are using `StaticFiles`, that CSS file would be served automatically by your **FastAPI** application at the URL `/static/styles.css`.

## More details

For more details, including how to test templates, check Starlette's docs on templates.
