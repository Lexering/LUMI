# Lumi con voz de ElevenLabs (móvil + ordenador)

ElevenLabs pone la voz en el móvil; Lumi sigue siendo el cerebro en tu
ordenador, con sus APIs, su memoria y sus herramientas. El puente
(`actions/elevenlabs_bridge.py`) conecta ambos.

```text
Móvil (voz) → ElevenLabs → túnel HTTPS → puente :5059 → panel móvil :5057 → Lumi
Ordenador ───────────────────────────────────────────────────────────────→ Lumi
```

## 1. Arranca el puente

1. Arranca Lumi como siempre.
2. Windows: doble clic en `Iniciar_puente_elevenlabs.bat`.
   Mac: la app vive en `~/Library/Application Support/Lumi/app`; abre
   Terminal y ejecuta:

   ```bash
   cd "$HOME/Library/Application Support/Lumi/app" && "$HOME/Library/Application Support/Lumi/venv/bin/python" actions/elevenlabs_bridge.py
   ```

   También hay un `Iniciar_puente_elevenlabs.command`; si macOS no lo
   ejecuta al hacer doble clic, dale permiso una vez con
   `chmod +x Iniciar_puente_elevenlabs.command`.
3. La consola muestra un **token**. Guárdalo: lo necesitas en el paso 3.
   Se guarda en `config/elevenlabs_bridge.json`, que está en `.gitignore`
   y nunca sube a GitHub.

El puente escucha solo en `127.0.0.1:5059`. Nadie de tu red puede llamarlo.

## 2. Expón solo el puente con un túnel HTTPS

ElevenLabs está en la nube y no puede llegar a tu `localhost`. Con
Cloudflare Tunnel no abres ningún puerto del router:

```bat
cloudflared tunnel --url http://127.0.0.1:5059
```

Eso da una URL temporal `https://....trycloudflare.com` para probar.
Para uso diario crea un túnel con nombre y tu propio dominio, y protege
el acceso con Cloudflare Access además del token del puente.

> **Nunca expongas el puerto 5000** (`server.py`): no tiene autenticación
> y cualquiera con la URL podría darle órdenes a tu ordenador.
> El panel móvil (5057) tampoco debería exponerse tal cual: su PIN es de
> 4 dígitos. El único puerto pensado para el túnel es el 5059.

## 3. Crea la herramienta en ElevenLabs

En tu agente personal, añade una herramienta **Webhook**:

| Campo | Valor |
|---|---|
| Nombre | `ask_lumi` |
| Descripción | Consulta a Lumi, el asistente personal del usuario que vive en su ordenador. Úsala siempre que pida datos, agenda, correos, estado del PC o cualquier acción. Lee su respuesta tal cual, sin inventar. |
| Método | `POST` |
| URL | `https://TU-TUNEL/ask` |
| Cabecera secreta | `Authorization` = `Bearer EL_TOKEN_DEL_PUENTE` |
| Parámetro del cuerpo | `message` (string, desde la conversación): la petición completa del usuario |
| Timeout | `120` segundos |

Y en las instrucciones del agente, algo como:

```text
Eres la voz de Lumi. Cuando el usuario pida información o una acción,
llama a ask_lumi con su petición completa y lee la respuesta en voz alta.
No inventes datos ni confirmes acciones que Lumi no haya confirmado.
Si ask_lumi falla, di que Lumi no responde y que revise si el ordenador
está encendido.
```

## 4. Pruébalo

Con Lumi y el puente arrancados, abre el enlace de tu agente de
ElevenLabs en el móvil y pregúntale, por ejemplo: «¿qué tengo hoy en la
agenda?». La respuesta debe venir de Lumi.

Prueba local sin ElevenLabs (PowerShell):

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:5059/ask `
  -Headers @{Authorization="Bearer EL_TOKEN"} `
  -ContentType "application/json" `
  -Body '{"message":"dime el estado del PC"}'
```

## Limitaciones conocidas

- Si el ordenador está apagado o dormido, Lumi no responde.
- Lumi también dirá la respuesta por los altavoces del PC (es su
  comportamiento actual con los mensajes del panel móvil).
- Una petición cada vez: si Lumi está ocupado, el puente devuelve 409.
- Tareas muy largas pueden superar el timeout; Lumi sigue trabajando y
  el resultado queda en su registro/panel móvil.
