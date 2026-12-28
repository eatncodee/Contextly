# Form Models

You can use **Pydantic models** to declare **form fields** in FastAPI.

To use forms, first install `python-multipart`.

Add it to your project:

```console
$ uv add python-multipart
```

This is supported since FastAPI version `0.113.0`. 🤓

## Pydantic Models for Forms

You just need to declare a **Pydantic model** with the fields you want to receive as **form fields**, and then declare the parameter as `Form`:

**FastAPI** will **extract** the data for **each field** from the **form data** in the request and give you the Pydantic model you defined.

For HTML checkboxes, declare boolean fields with a default of `False`.

## Check the Docs

You can verify it in the docs UI at `/docs`:

## Forbid Extra Form Fields

In some special use cases (probably not very common), you might want to **restrict** the form fields to only those declared in the Pydantic model. And **forbid** any **extra** fields.

This is supported since FastAPI version `0.114.0`. 🤓

You can use Pydantic's model configuration to `forbid` any `extra` fields:

If a client tries to send some extra data, they will receive an **error** response.

For example, if the client tries to send the form fields:

* `username`: `Rick`
* `password`: `Portal Gun`
* `extra`: `Mr. Poopybutthole`

They will receive an error response telling them that the field `extra` is not allowed:

```json
{
    "detail": [
        {
            "type": "extra_forbidden",
            "loc": ["body", "extra"],
            "msg": "Extra inputs are not permitted",
            "input": "Mr. Poopybutthole"
        }
    ]
}
```

## Combine Form Models

You can combine multiple form models with individual `Form` parameters.

The client sends `name`, `tags`, and `token` as form fields. Each model validates the form fields independently.

Each model's `extra` configuration applies to all form fields, including fields and files declared in other parameters or dependencies. With `extra="forbid"`, any field outside that model is rejected. With `extra="allow"`, those fields are included as model extras.

If multiple declarations use the same form field name, each validates that field's value. Use compatible types and constraints for shared fields so the OpenAPI schema can describe them consistently.

## Optional Form Models

Declare a form model with `| None` and a default of `None` to make the group optional.

If neither `name` nor `age` is sent, `profile` is `None`. If either is sent, FastAPI validates the model and requires both fields. An empty submitted value also counts as supplying a field.

Using `| None` without a default still makes the parameter required.

Extra fields follow the model's `extra` configuration. Ignored extras do not make the model present.

An optional model containing only unchecked checkboxes is omitted. Send a value such as `enabled=false` to supply it explicitly.

## Optional Unions of Form Models

You can also use an optional union of models.

If no form fields are sent, `contact` is `None`. Send `kind=person` with `name`, or `kind=company` with `company_name`. The discriminator selects which model to validate.

## Combine Unions of Form Models

You can combine unions with other form models, individual `Form` parameters, and `File` parameters. Each union is validated independently.

Send all fields in the same form. For example, send `contact_type=person`, `name=Rick`, `notification_type=email`, `email=rick@example.com`, and `token=secret`.

Omit the notification fields to leave `notification` as `None`.

## Form Models and Files

You can also combine a form model with file parameters.

Here the client sends the `name` field and the `avatar` file using `multipart/form-data`.

## Summary

You can use Pydantic models to declare form fields in FastAPI. 😎
