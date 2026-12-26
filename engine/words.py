"""What the panel says. English is the key; the other languages are looked up by it."""
import ctypes

SPANISH = 0x0A
STATES = {"ok": "New work can start", "tight": "Heavy jobs are waiting", "holding": "Holding new work",
          "manual": "Paused by you", "blind": "No readings: not holding"}

ES = {
    # Names
    "CPU temp": "CPU", "GPU temp": "GPU", "RAM": "memoria", "Commit": "memoria comprometida", "VRAM": "memoria de la GPU",
    "CPU temperature": "Temperatura de la CPU", "GPU temperature": "Temperatura de la GPU", "GPU memory": "Memoria de la GPU", "GPU usage": "Ocupación de la GPU",
    "Memory": "Memoria", "Committed memory": "Memoria comprometida", "Committed": "Mem. comprom.", "CPU heat": "Calor CPU", "GPU heat": "Calor GPU",
    "GPU mem.": "Mem. GPU", "Mem.": "Mem.", "{name} (agents)": "{name} (agentes)",
    # State
    "New work can start": "El trabajo nuevo puede empezar", "Heavy jobs are waiting": "Trabajos pesados en espera",
    "Holding new work": "Reteniendo trabajo nuevo", "Paused by you": "Pausado por ti", "No readings: not holding": "Sin lecturas: no retiene",
    "Playing {game}": "Jugando a {game}",
    "PC idle: more jobs at once": "PC sin usar: más trabajos a la vez", "Limited: {name}": "Limitado: {name}",
    "{game} is no longer a game. Undo": "{game} ya no cuenta como juego. Deshacer", "queued #{position}": "en cola, puesto {position}",
    "Open": "Abrir", "Hide": "Ocultar", "Close Headroom (stops holding)": "Apagar Headroom (deja de retener)",
    # Meters
    "no sensor": "sin sensor", "▲ over limit": "▲ sobre el límite", "near limit": "cerca del límite", "limit {value}": "límite {value}",
    "used by the game": "la usa el juego", "{used} of {total} GB": "{used} de {total} GB",
    "{used} of {total} W ({share}%)": "{used} de {total} W ({share} %)",
    "{free} of {threads} threads free": "{free} de {threads} hilos libres", "full": "a tope",
    "full, {count} threads wait": "a tope, {count} hilos esperan", "overloaded, {count} wait": "saturada, {count} esperan",
    # Programs
    "Heaviest programs": "Lo que más gasta", "Click one to limit its CPU": "Clic en uno para limitar su CPU",
    "limited to {some} of {all} threads": "limitado a {some} de {all} hilos de CPU", "slowed for now: {some} of {all} threads": "frenado: {some} de {all} hilos",
    "Windows does not allow limiting it": "Windows no deja limitarlo",
    # Jobs
    "Agents": "Agentes", "An agent": "Un agente", "Working": "Trabajando", "Running a command": "Ejecuta una orden", "Editing {what}": "Edita {what}", "Reading {what}": "Lee {what}",
    "Searching: {what}": "Busca: {what}", "Looking at {what}": "Mira {what}", "Starting an agent: {what}": "Lanza un agente: {what}",
    "Planning": "Se organiza", "Waiting for your answer": "Espera tu respuesta", "Thinking": "Pensando", "Using {what}": "Usa {what}",
    "{running} running · {waiting} queued": "{running} en marcha · {waiting} en cola",
    "heavy jobs at once: {count}": "pesados a la vez: {count}", "heavy jobs at once: {count} (now {now})": "pesados a la vez: {count} (ahora {now})",
    "Nothing running or queued": "Nada en marcha ni en cola", "and {count} more": "y {count} más", "Nothing is queued.": "No hay nada en cola.",
    "Resume new work": "Reanudar", "Pause new work": "Pausar el trabajo nuevo", "Let the next one through": "Dejar pasar el siguiente",
    "config.json has an error: these are the original values. Yours are in config.json.bad":
        "config.json tiene un error: estos son los valores originales. Los tuyos están en config.json.bad",
    # Alerts
    "1 job is waiting": "Hay 1 trabajo esperando", "{count} jobs are waiting": "Hay {count} trabajos esperando", "Limit {name}": "Limitar {name}",
    "1 job gave up waiting": "1 trabajo se cansó de esperar", "{count} jobs gave up waiting": "{count} trabajos se cansaron de esperar",
    "Tell the agent to carry on in: {name}": "Dile al agente que siga en: {name}",
    "Close something that uses a lot of memory, or let it through below.": "Cierra algo que use mucha memoria o déjalo pasar abajo.",
    "Something is filling the graphics card. Close it, or let the job through below.": "Algo está llenando la gráfica. Ciérralo o deja pasar el trabajo abajo.",
    "Close what uses the most, or let it through below.": "Cierra lo que más gasta o déjalo pasar abajo.",
    "If it goes on, close the heaviest program and check the fans.": "Si sigue así, cierra lo que más gasta y mira los ventiladores.",
    "Nothing is being held. Close Headroom and open it again with /headroom.": "No se está reteniendo nada. Apaga Headroom y ábrelo con /headroom.",
    "{what} too hot": "{what} demasiado caliente", "CPU and GPU": "CPU y GPU", "No sensor readings": "Sin lecturas de los sensores",
    # What is going on
    "What is going on": "Qué está pasando", "See it all": "Verlo todo", "Uses the most memory": "Lo que más memoria usa", "Waiting": "En espera",
    "Remove the alert": "Quitar el aviso", "▼ More": "▼ Más", "▲ To the top": "▲ Al principio", "The mouse wheel works too.": "También puedes usar la rueda del ratón.", "{time} ago": "hace {time}",
    "Click to see it all: why, what waits and what to do.": "Pulsa para verlo todo: por qué, qué espera y qué hacer.",
    "These did not run. Tell the agent to carry on in each conversation:": "Esto no se ejecutó. Dile al agente que siga en cada conversación:",
    "Nothing is being held.": "No se está reteniendo nada.",
    "Only heavy jobs wait: builds, tests, installs... The rest goes on.": "Solo esperan los trabajos pesados: compilar, probar, instalar... Lo demás sigue.",
    "Heavy jobs wait until it goes down. Small ones start one at a time, spaced out. What is running goes on.":
        "Los trabajos pesados esperan a que baje. Los pequeños pasan de uno en uno, espaciados. Lo que está en marcha sigue.",
    "The agents start nothing new until it goes down. What is running goes on.": "Los agentes no empiezan nada nuevo hasta que baje. Lo que está en marcha sigue.",
    "The agents start nothing new until you resume.": "Los agentes no empiezan nada nuevo hasta que reanudes.",
    "Without readings there is no way to know how loaded the PC is.": "Sin lecturas no hay forma de saber lo cargado que va el PC.",
    # Who fills the memory
    "Told to use less memory": "Avisados de que gastan mucha memoria", "Could not be told": "No se les pudo avisar",
    "Its conversation is closed, or was open before Headroom was updated.":
        "Su conversación está cerrada, o se abrió antes de actualizar Headroom.",
    "Warn agents filling memory": "Avisar si llenan la memoria",
    "When memory is short, the agents whose programs hold a quarter of it are told, so that they stop them or use less. Headroom stops nothing.":
        "Cuando falta memoria se avisa a los agentes cuyos programas ocupan la cuarta parte, para que los paren o gasten menos. Headroom no para nada.",
    # Peaks
    "Peaks": "Picos", "Last 3 hours": "Últimas 3 horas", "No data yet": "Aún no hay datos", "No peaks in the last 24 hours": "Ningún pico en las últimas 24 horas",
    "now": "ahora", "{count} s": "{count} s", "{count} min": "{count} min", "yesterday {time}": "ayer {time}", "unknown": "desconocido", "playing {game}": "jugando a {game}",
    # Options
    "Options": "Opciones", "General": "General", "Limits": "Límites", "Programs": "Programas", "On": "Sí", "Off": "No", "Done": "Listo",
    "Start with Windows": "Iniciar con Windows", "Start minimized": "Empezar minimizado", "Always visible": "Siempre visible",
    "Sound when it needs you": "Sonido al avisar", "Agents in the background": "Agentes en segundo plano", "Give way to games": "Ceder ante los juegos", "Do more when I am away": "Hacer más si no estoy",
    "Language": "Idioma", "Automatic": "Automático", "Tell me after waiting": "Avisar si espera más de", "Heavy jobs at once": "Pesados a la vez",
    "Hold at": "Retener en", "Release at": "Soltar en", "Click again to confirm": "Pulsa otra vez para confirmar", "Restore the original values": "Restaurar valores originales",
    "Slow": "Frenar", "Game": "Juego", "Other agents": "Otros agentes",
    "Restart {name} to apply it": "Reinicia {name} para aplicarlo", "In Codex, accept it with /hooks": "En Codex, acéptalo con /hooks",
    "{name}'s settings file has an error: not changed": "El archivo de {name} tiene un error: no lo he cambiado",
    # Explanations
    "No reading, so heat does not hold anything. Open Core Temp, or LibreHardwareMonitor with its web server on.":
        "Sin lectura, el calor no retiene nada. Abre Core Temp, o LibreHardwareMonitor con su servidor web activado.",
    "How hot the processor is. Above the limit, the white mark, new work waits until it cools.":
        "Lo caliente que está el procesador. Por encima del límite, la marca blanca, el trabajo nuevo espera a que se enfríe.",
    "How hot the graphics card is. Above the limit new work waits. In a game only its safe maximum counts.":
        "Lo caliente que está la gráfica. Por encima del límite, el trabajo nuevo espera. En un juego solo cuenta su máximo seguro.",
    "How much of the processor is in use. Above the limit heavy jobs wait; what is running goes on.":
        "Cuánto procesador se está usando. Por encima del límite, los trabajos pesados esperan; lo que ya está en marcha sigue.",
    "How much of the time the graphics card is busy. It is not counted while you play: the game is meant to fill it.":
        "Cuánto tiempo está ocupada la gráfica. Mientras juegas no cuenta: lo normal es que el juego la llene.",
    "It draws {watts}. With its power limited it may be busy all the time and still draw little. Watts hold nothing.":
        "Gasta {watts}. Con la potencia limitada puede estar siempre ocupada y gastar poco. Los vatios no retienen nada.",
    "Now: {room}. Full is making the most of it, but with more than {threads} threads waiting each goes at less than half speed.":
        "Ahora: {room}. Ir a tope es aprovecharlo, pero si esperan más de {threads} hilos cada uno va a menos de la mitad de velocidad.",
    "The graphics card's own memory. When it runs out, games and video stutter.":
        "La memoria propia de la gráfica. Si se acaba, los juegos y el vídeo van a tirones.",
    "Memory in use. When it runs out, Windows moves it to disk and everything crawls.":
        "La memoria en uso. Si se acaba, Windows la pasa al disco y todo se arrastra.",
    "Memory promised to programs, counting what is on disk. When it runs out, programs close by themselves.":
        "La memoria prometida a los programas, contando la del disco. Si se acaba, los programas se cierran solos.",
    "Moves where holding starts. Where it ends moves with it.": "Cambia a partir de cuándo retiene. El punto en que suelta se mueve a la par.",
    "{count} processes. Click: half of the processor's threads. Again: a quarter. Again: no limit.":
        "{count} procesos. Un clic: la mitad de los hilos del procesador. Otro: un cuarto. Otro: sin límite.",
    "{count} processes of browsers without a window, opened by an agent. Limiting them does not touch yours.":
        "{count} procesos de navegadores sin ventana que ha abierto un agente. Limitarlos no toca el tuyo.",
    "It belongs to Windows and is never limited.": "Es de Windows y nunca se limita.",
    "Builds, tests, installs, video... The ones over this number wait even if the PC is idle.":
        "Compilar, probar, instalar, vídeo... Los que pasen de este número esperan aunque el PC vaya sobrado.",
    "Click to put this job first in the queue.": "Clic para poner este trabajo el primero de la cola.",
    "Click to give this session priority: its jobs go first until you click again.":
        "Clic para dar prioridad a esta sesión: sus trabajos pasan primero hasta que vuelvas a pulsar.",
    "Nothing new from the agents starts until you resume. After 15 minutes waiting an agent gives up, and you have to tell it to carry on.":
        "Los agentes no empiezan nada nuevo hasta que reanudes. Tras 15 minutos esperando se cansan, y tendrás que decirles que sigan.",
    "Starts the first job of the queue now, even over the limits.": "Arranca ya el primero de la cola, aunque se pase de los límites.",
    "Peaks: when something filled up or got hot, and which program did it.": "Picos: cuándo se llenó o se calentó algo, y qué programa fue.",
    "Puts it away by the clock. It keeps working.": "Lo guarda junto al reloj. Sigue funcionando.",
    "The logo fills as the PC gets close to its limits.": "El logo se llena según el PC se acerca a sus límites.",
    "While you play, agents' work uses only spare processor time and one heavy job runs at once. Click if this is not a game.":
        "Mientras juegas, los agentes solo usan el procesador que sobra y hacen un trabajo pesado a la vez. Pulsa si esto no es un juego.",
    "No keyboard, mouse or video for a while: twice as many heavy jobs may run. Heat limits do not change.":
        "Llevas un rato sin tocar el PC ni ver un vídeo: puede haber el doble de trabajos pesados. Los límites de calor no cambian.",
    "On: it stays, and the other apps make room for it. Off: it goes away when you click elsewhere.":
        "Sí: se queda fijo y las demás apps le hacen sitio. No: se guarda al pulsar fuera.",
    "It starts as an icon by the clock, and makes room only when you open it.":
        "Empieza como un icono junto al reloj y solo se hace sitio cuando lo abres.",
    "In a game, agents' work uses only spare processor time and one heavy job at once.":
        "En un juego, los agentes solo usan el procesador que sobra y hacen un trabajo pesado a la vez.",
    "After 10 minutes without keyboard, mouse or video playing, twice as many heavy jobs may run.":
        "Tras 10 minutos sin teclado, ratón ni vídeo en marcha, puede haber el doble de trabajos pesados.",
    "How long a job waits with nothing running before it tells you.":
        "Cuánto espera un trabajo, sin otro en marcha que vaya a dejar sitio, antes de avisarte.",
    "A chime when a job waits too long or something gets hot. Never in a game.": "Un sonido si un trabajo espera demasiado o algo se calienta. Nunca en un juego.",
    "Holding starts at the first value and ends when what got there is below the second.":
        "Empieza a retener en el primer valor y suelta cuando lo que llegó a él baja del segundo.",
    "Slow: half of its threads while the CPU is full or hot. Game: give way to it when it is in front.":
        "Frenar: la mitad de sus hilos cuando la CPU está llena o caliente. Juego: cederle el paso cuando esté delante.",
    "Holds this agent's commands too, by adding a hook to its settings. Turning it off removes it.":
        "Retiene también los comandos de este agente, añadiendo una línea a su configuración. Al apagarlo se quita.",
    "Agents' work runs with what you leave free, so the PC stays smooth. A full processor then holds heavy jobs only.":
        "Los agentes trabajan con lo que tú dejas libre y el PC va fluido. Así, un procesador lleno solo retiene los trabajos pesados.",
    # Reasons
    "paused by you": "pausado por ti", "sensor readings stopped": "los sensores han dejado de responder", "no sensor data": "sin datos de los sensores",
    "releasing the queue one at a time": "soltando la cola de uno en uno", "letting the last job settle": "esperando a ver cuánto ocupa el último",
    "waiting behind an earlier heavy job": "hay un trabajo pesado antes",
    "{count} heavy job already running": "ya hay {count} trabajo pesado en marcha", "{count} heavy jobs already running": "ya hay {count} trabajos pesados en marcha",
    "{name} {value}{unit} (limit {limit}{unit})": "{name} {value}{unit} (límite {limit}{unit})",
    "waiting for headroom: {name} {value}{unit} (needs {need}{unit})": "esperando margen: {name} {value}{unit} (debe bajar a {need}{unit})",
    "waiting for headroom: steady for {seconds} s more": "esperando margen: {seconds} s más de calma",
}


class Words:
    def __init__(self, config):
        self.config = config
        self.system = ctypes.WinDLL("kernel32").GetUserDefaultUILanguage() & 0x3FF

    def is_spanish(self):
        choice = self.config.get("language", "auto")
        return choice == "es" or (choice == "auto" and self.system == SPANISH)

    def __call__(self, text, **params):
        if self.is_spanish():
            text = ES.get(text, text)
            params = {key: ES.get(value, value) if isinstance(value, str) else value for key, value in params.items()}
        return text.format(**params) if params else text
