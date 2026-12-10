# Lumi Voice gratis

Alternativa sin ElevenLabs para hablar con Lumi desde el móvil.

## Cómo funciona

1. Arranca Lumi y el puente (`actions/elevenlabs_bridge.py`).
2. Expón solo el puerto 5059 con un túnel HTTPS.
3. Abre en el móvil `https://TU-TUNEL/voice`.
4. Pega el token del puente una sola vez; queda guardado en ese móvil.
5. Pulsa el micrófono, habla y pulsa otra vez para enviar.

El audio se transcribe con el sistema que Lumi ya usa en su panel móvil,
Lumi responde con sus datos reales y el móvil lee la respuesta con su voz
integrada. También puedes escribir en vez de hablar.

## Seguridad

- La página no contiene el token: lo pide y lo guarda en el navegador del móvil.
- `/ask` y `/voice-audio` exigen `Authorization: Bearer <token>`.
- No compartas el enlace junto con el token.
- El túnel temporal cambia de dirección al reiniciarse; para uso diario
  conviene una dirección estable y arranque automático.
