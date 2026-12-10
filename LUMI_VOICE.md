# Lumi Voice gratis

Interfaz móvil de llamada para hablar con Lumi sin ElevenLabs.

## Instalación en Mac, sin Terminal

1. Actualiza Lumi.
2. Abre `~/Library/Application Support/Lumi/app`.
3. Haz doble clic en `Instalar_Lumi_Voice.command`.
   Si macOS lo bloquea, clic derecho → Abrir → Abrir.
4. El puente y el túnel quedan como servicios de macOS:
   arrancan al iniciar sesión, se reinician si se caen y no necesitan Terminal.

Si Tailscale está instalado e iniciado en el Mac, el instalador activa
Tailscale Funnel y Lumi Voice queda en una dirección estable
`https://<mac>.<tailnet>.ts.net/voice`, guardada en
`config/lumi_voice_url.txt`. Sin Tailscale usa el túnel temporal de
Cloudflare, cuya dirección puede cambiar.

## Sincronización

- Cada pregunta va a la misma Lumi del Mac: misma memoria, agenda, tareas,
  herramientas y APIs.
- Si pides añadir una cita o cualquier acción que Lumi sepa hacer, se hace
  en el Mac y aparece allí.
- Si Lumi está cerrada pero el Mac está encendido y despierto, el puente la
  arranca antes de pasarle la petición.
- Si el Mac está apagado o dormido, nadie puede acceder a sus datos locales
  hasta que despierte; eso requiere Wake-on-LAN o una copia en la nube con
  cola de sincronización.

## Seguridad

- La página pide el token una vez y lo guarda solo en ese móvil.
- `/ask`, `/ask-async`, `/voice-audio`, `/voice-tts` y `/job/...` exigen
  `Authorization: Bearer <token>`.
- No compartas el enlace junto con el token.
