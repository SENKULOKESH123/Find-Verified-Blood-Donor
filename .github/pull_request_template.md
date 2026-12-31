## Summary

<!-- What changed and why. Link the issue: "Closes #12". -->

## Type of change

- [ ] Bug fix
- [ ] New feature
- [ ] Documentation
- [ ] Tests
- [ ] Refactor / maintenance

## How was this tested?

```bash
python3 -m unittest discover -s tests -v
```

<!-- Describe manual verification, e.g. "registered a hospital, approved it as admin,
created a request, confirmed the pending-hospital 403". -->

## API changes

<!-- Before/after request and response, if any endpoint changed. Otherwise "none". -->

## Privacy impact

- [ ] Does **not** touch phone numbers, consent or alert dispatch
- [ ] Touches them — described below:
      <!-- Explain how consent is preserved and that search still leaks no phone numbers. -->

## Checklist

- [ ] Tests added or updated
- [ ] `python3 -m unittest discover -s tests -v` passes
- [ ] `python3 -m py_compile server.py tests/test_server.py` passes
- [ ] `node --check app/app.js` passes
- [ ] No third-party Python packages added
- [ ] `docs/api.md` updated if an endpoint changed
- [ ] `CHANGELOG.md` updated under *Unreleased*
- [ ] No real credentials, phone numbers or donor data in the diff
