# Query Parameter Models

If you have a group of **query parameters** that are related, you can create a **Pydantic model** to declare them.

This would allow you to **re-use the model** in **multiple places** and also to declare validations and metadata for all the parameters at once. 😎

This is supported since FastAPI version `0.115.0`. 🤓

## Query Parameters with a Pydantic Model

Declare the **query parameters** that you need in a **Pydantic model**, and then declare the parameter as `Query`:

**FastAPI** will **extract** the data for **each field** from the **query parameters** in the request and give you the Pydantic model you defined.

## Check the Docs

You can see the query parameters in the docs UI at `/docs`:

## Forbid Extra Query Parameters

In some special use cases (probably not very common), you might want to **restrict** the query parameters that you want to receive.

You can use Pydantic's model configuration to `forbid` any `extra` fields:

If a client tries to send some **extra** data in the **query parameters**, they will receive an **error** response.

For example, if the client tries to send a `tool` query parameter with a value of `plumbus`, like:

```http
https://example.com/items/?limit=10&tool=plumbus
```

They will receive an **error** response telling them that the query parameter `tool` is not allowed:

```json
{
    "detail": [
        {
            "type": "extra_forbidden",
            "loc": ["query", "tool"],
            "msg": "Extra inputs are not permitted",
            "input": "plumbus"
        }
    ]
}
```

## Combine Parameter Models

You can declare multiple query parameter models, and combine them with individual query parameters or dependencies.

The request parameters stay at the same level.

```http
https://example.com/items/?limit=5&offset=10&tags=red&tags=blue&search=shirt
```

There are no `pagination` or `filters` keys in the query string. Each model validates the query parameters independently, with its own defaults, field validators, and model validators. The same applies when the models or individual parameters are declared in dependencies.

If models share a parameter name or alias, each model validates that request parameter independently. Use distinct names or aliases for independent values. OpenAPI lists a shared parameter once, as it does for parameters shared with dependencies, so shared declarations should describe the same type and constraints.

Each model's `extra` configuration applies to all query parameters, including those declared in other models or dependencies. With `extra="forbid"`, any parameter outside that model is rejected. With `extra="allow"`, those parameters are included as model extras.

This also works for `Header` and `Cookie` models.

## Optional Query Parameter Models

Declare a query parameter model with `| None` and a default of `None` to make the group optional.

If neither `start` nor `end` is sent, `date_range` is `None`. If either is sent, FastAPI validates the model and requires both fields.

Using `| None` without a default still makes the parameter required.

Extra parameters follow the model's `extra` configuration. Ignored extras do not make the model present.

OpenAPI lists the group's fields individually and marks them as optional.

You can also declare optional header parameter models and cookie parameter models.

## Summary

You can use **Pydantic models** to declare **query parameters** in **FastAPI**. 😎

Spoiler alert: you can also use Pydantic models to declare cookies and headers, but you will read about that later in the tutorial. 🤫
