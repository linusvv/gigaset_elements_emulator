# Tests of the Raumheizung integration

They need Home Assistant itself, unlike the gateway tests in `tests/`:

```
python -m venv .venv
.venv/bin/pip install pytest-homeassistant-custom-component
.venv/bin/pytest tests_ha
```

Run from the repository root, so `custom_components/raumheizung` is found.
