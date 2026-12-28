# TeleSender Changelog

## 1.1.0
**Heroku / Hikka compatibility**
- Add a built-in compatibility layer that runs single-file Hikka and Heroku modules alongside native TeleSender plugins.
- Support module installation and repositories with `.dlmod`, `.loadmod`, `.unloadmod`, `.addrepo`, `.delrepo` and `.hhelp`.
- Provide inline forms, translations, settings, terminal and update handling for compatible modules.
- Document module compatibility and licensing in the README.

## 1.0.1
**Security**
- Harden Git plugin source validation and fail closed on DNS resolution errors.
- Pin SSH Git operations to verified IPs with HostKeyAlias to reduce DNS rebinding risk.
- Keep HTTP(S) Git protections: redirect blocking and curloptResolve pinning.
- Reject unsafe/unknown Git URL schemes and option-like sources.

**Web/Runtime hardening**
- Enforce request body limits, including chunked/non-upload paths.
- Use trusted-proxy-aware X-Forwarded-For handling (right-to-left).
- Bind 2FA status/consume to browser secret + atomic one-time consume.
- Add bounded WebSocket broadcast backpressure.

## 1.0.0
- Initial TeleSender release
