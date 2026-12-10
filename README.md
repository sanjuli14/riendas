# Riendas

Herramienta para Debian que controla la RAM de tus programas para que no se disparen. Está pensada sobre todo para **PCs lentas o con poca RAM**, y para los procesos que una IA lanza "por gusto": servidores de desarrollo que quedan corriendo, builds pesados, Chrome headless, etc.

- **Matar rápido** un proceso con **todos sus hijos**, por PID, nombre o puerto.
- **Límite de RAM/CPU/procesos** de verdad (cgroups v2): lo que corra dentro no puede tumbar tu PC, ni con una fork bomb.
- **Terminal para la IA**: todo lo que el agente ejecute ahí hereda el límite. Con **perfiles** (ligero, normal, pesado) y un **envoltorio** para que `claude`, `aider` o `codex` arranquen siempre limitados.
- **Grupos de trabajo**: Android Studio + VS Code + Claude + navegador con un límite conjunto, que se **congelan**, reanudan o cierran juntos.
- **Congelar en vez de matar**: pausa un grupo o un proceso sin perder su trabajo y reanúdalo después.
- **Vigilante** en segundo plano: reglas por proceso (con **notificaciones con botones**: Matar / Darle +1G / Congelar / Ignorar), **detector de fugas**, cierre de servidores huérfanos y actuación de emergencia si la RAM se agota.
- **Historial**: `riendas log` cuenta qué se cerró, congeló o avisó, cuándo y por qué.
- **Limpieza**: cachés de pip/npm/etc., papelera, apt, logs y swap.
- **Ventana gráfica** (GTK4 + libadwaita) para verlo y configurarlo todo, e **ícono en la bandeja** con la RAM y el botón de pánico.
- **Interfaz interactiva** en la terminal, y comandos sueltos para scripts y atajos.

## Si tu PC tiene poca RAM (8 GB o menos)
Lo que más se nota, en este orden:
```bash
riendas zram --activar          # swap comprimida en la RAM: cabe ~3 veces más y es mucho más rápida que el disco
riendas proteger                # si falta RAM, se la quita a los programas antes que al escritorio
riendas grupo plantilla navegador   # el navegador con el 40 % de la RAM: si se pasa, se cierra una pestaña, no la PC
systemctl --user enable --now riendas-watch   # el vigilante (gasta ~0,3 % de un núcleo y ~20 MB)
```
Los dos primeros piden contraseña una vez. También están en la ventana (pestaña Resumen → "Para PCs con poca RAM"). `riendas doctor` te dice qué te falta.

Todos los límites de fábrica están en **% de la RAM total** (la terminal IA, un 35 %; el perfil ligero, un 20 %), así que se ajustan solos a cada PC. Puedes escribir tamaños fijos (`2G`) o porcentajes (`35%`) en cualquier sitio.

- **zram** instala `systemd-zram-generator` y crea una zram de la mitad de tu RAM con `zstd`. Si ya tenías `/etc/systemd/zram-generator.conf` hecho a mano, no lo toca. `riendas zram --quitar` lo deshace.
- **proteger** reserva para tu sesión un 15 % de la RAM (entre 768 MB y 2 GB) y la reparte entre el escritorio (gnome-shell, kwin, plasmashell) y el audio (pipewire). No es memoria apartada: si nadie más la necesita, la usan los programas. Funciona en GNOME y KDE con systemd. `riendas proteger --quitar` lo deshace.

## Instalación

Requisitos: Debian 12 o superior (o una derivada como Ubuntu 24.04+, Mint o MX) con escritorio y systemd.

### Opción 1: repositorio APT (recomendada, se actualiza sola)

```bash
sudo wget -qO /usr/share/keyrings/riendas.gpg https://sanjuli14.github.io/riendas/riendas.gpg
sudo wget -qO /etc/apt/sources.list.d/riendas.sources https://sanjuli14.github.io/riendas/riendas.sources
sudo apt update && sudo apt install riendas
riendas doctor
riendas config --init                          # crea ~/.config/riendas/config.toml
systemctl --user enable --now riendas-watch    # activa el vigilante (opcional)
```

`apt` instala solo las dependencias (`python3-psutil`, `python3-textual`, GTK4/libadwaita, AppIndicator, `libnotify-bin`, `pkexec`). El paquete además delega memoria, CPU e IO a los usuarios en systemd. Si `riendas doctor` dice que faltan controladores, **cierra sesión y vuelve a entrar**.

Las versiones nuevas llegan con `sudo apt upgrade`. También puedes bajar el `.deb` suelto de la [última versión](https://github.com/sanjuli14/riendas/releases/latest) e instalarlo con `sudo apt install ./riendas_*_all.deb`, pero así no se actualiza solo.

Para desinstalar, ver [Desinstalar](#desinstalar) (y si usaste el repositorio: `sudo rm /etc/apt/sources.list.d/riendas.sources /usr/share/keyrings/riendas.gpg`).

### Opción 2: desde el código (sin root para el programa)

```bash
git clone https://github.com/sanjuli14/riendas.git && cd riendas
./install.sh
riendas doctor
```

El instalador:
1. instala con apt lo que hace falta (python3-venv, psutil, notify-send, pkexec),
2. crea un entorno aislado en `~/.local/share/riendas` y deja el comando en `~/.local/bin/riendas`,
3. copia la configuración a `~/.config/riendas/config.toml`,
4. **si hace falta, te ofrece delegar memoria y CPU a tu usuario.** Sin eso, los límites de RAM no tienen efecto. Después de aceptar, **cierra sesión y vuelve a entrar**,
5. te ofrece activar el vigilante como servicio de usuario.

Si no puedes descargar de PyPI, se instala igual la versión de comandos; solo la interfaz (`textual`) queda desactivada.

Para desinstalar: `./uninstall.sh` (deja tu configuración) o `./uninstall.sh --todo`. Antes deshace todo lo que Riendas configuró (ver [Desinstalar](#desinstalar)).

### Opción 3: con pip, para desarrollar

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m riendas doctor
```

## Uso

### Ventana gráfica
```bash
riendas gui          # o busca "Riendas" en el menú de aplicaciones
```
Cinco pestañas:
- **Resumen:** RAM, swap y grupos con límite en vivo (congelar, cambiar límite o parar cada grupo), **grupos de trabajo** (crear, editar, meter lo abierto, congelar/reanudar, cerrar), interruptor del vigilante, bandeja al iniciar sesión y botones de pánico.
- **Procesos:** tabla ordenable con filtro y vistas de todos / puertos / huérfanos. Terminar, forzar o limitar el proceso seleccionado.
- **Servicios:** Wi-Fi y Bluetooth con un interruptor, y todos los servicios de systemd (del sistema y de tu sesión) con la RAM que gasta cada uno. Marca los que quieras cambiar y pulsa **Aplicar cambios**: los del sistema piden contraseña una sola vez.
- **Configuración:** límites de la terminal IA (también el máximo de procesos), ajustes del vigilante (fugas, huérfanos), procesos protegidos y reglas, sin tocar el archivo a mano. Al guardar valida todo, deja una copia `config.toml.bak` la primera vez y reinicia el vigilante si está activo.
- **Limpieza:** cada tarea con su tamaño estimado; las de sistema piden contraseña.

### Bandeja del sistema
```bash
riendas tray
```
El ícono es el **% de RAM en uso** dentro de un cuadro de color: **verde** hasta 70 %, **amarillo** hasta 85 %, **rojo** por encima (o si queda menos del 15 % disponible). El menú trae: **grupos activos** (cada uno con congelar/reanudar, parar, y en los grupos de trabajo "meter lo que está abierto" y "abrir sus programas"), abrir la ventana, terminal IA, **limpiar** cachés y papelera, últimos sucesos del historial, pánico, pánico fuerte y activar o desactivar el vigilante. Para que arranque con la sesión, actívalo en la pestaña Resumen.

En **KDE Plasma** se ve nativo (AppIndicator habla StatusNotifierItem, el protocolo de bandeja de Plasma).

> **GNOME** no muestra íconos de bandeja por defecto: instala `gnome-shell-extension-appindicator`, cierra sesión y actívala en Extensiones. Ubuntu ya la trae. KDE, XFCE, Cinnamon y MATE los muestran sin nada extra.

### Interfaz en la terminal
```bash
riendas
```
> Necesita `textual` 0.61 o superior. Debian 13 lo trae; Ubuntu 24.04 trae uno demasiado viejo, así que ahí usa `riendas gui` o instala textual con pip (opción 2 o 3).
| Tecla | Acción |
|---|---|
| `1` `2` `3` `4` | Vistas: procesos · puertos · huérfanos · grupos con límite |
| `k` / `K` | Terminar el árbol seleccionado (cierre limpio / forzado) |
| `l` | Poner límite de RAM al proceso seleccionado (o cambiarlo a un grupo) |
| `z` | Congelar / reanudar el proceso o grupo seleccionado |
| `s` | Ordenar por RAM → RAM del árbol → CPU |
| `/` | Filtrar |
| `c` | Limpiar cachés de desarrollo y papelera |
| `p` | Pánico: parar todos los grupos con límite |
| `q` | Salir |

### Lo más útil para trabajar con IA
```bash
riendas ia                    # terminal limitada (por defecto 35 % de la RAM, freno al 30 %, sin swap, CPU automática)
riendas ia -m 6G              # con otros límites (o -m 50% de tu RAM)
riendas ia --perfil pesado    # perfiles: ligero (20 %), normal (lo de [ai]) y pesado (55 % de la RAM), o los tuyos
riendas ia --ventana          # abrirla en una ventana de terminal nueva
riendas run -m 2G -- npm run dev     # un comando concreto con límite
riendas run --procesos 500 -- ./script.sh   # además, como mucho 500 procesos/hilos
riendas grupos                # ver los grupos activos y cuánto usan
riendas congelar riendas-ia   # pausar un grupo sin perder nada (y 'riendas reanudar riendas-ia')
riendas stop all              # cerrar todo lo que hay dentro de los grupos
```

#### CPU: no hace falta tocarla
Hay dos formas de controlar la CPU, y se comportan muy distinto:
- **Tope** (`CPUQuota`): el grupo no pasa de X % **aunque la PC esté libre**. Cuando gasta su cuota, todos sus hilos esperan al siguiente periodo de 100 ms. En un navegador o un IDE eso se nota como **tirones**.
- **Prioridad** (`CPUWeight`): no frena nada mientras haya CPU libre. Solo decide quién gana cuando falta.

Por defecto (`cpu = "auto"`) Riendas lo calcula solo:
- **La IA** (`riendas ia`, `riendas run`, el envoltorio) recibe un tope amplio, todos tus núcleos menos 1 de cada 4 (con 8 núcleos, 600 %), y **prioridad baja**. Así un build de la IA nunca se queda con toda la CPU, y si compite con tus programas, ganan los tuyos.
- **Lo que usas tú** (programas limitados con `riendas limit`, grupos de trabajo): **sin tope de CPU**, solo RAM.

Solo pon un número si de verdad quieres un tope fijo (`--cpu 200` = dos núcleos). `--cpu 0` quita el tope. Si un grupo choca con su tope, `riendas grupos` lo marca como "⚠ CPU frenada".

#### Que la IA vaya siempre limitada, sin acordarte
```bash
riendas envolver                         # claude, aider, codex y gemini (o los de [wrap])
riendas envolver claude -p pesado        # solo claude, con el perfil pesado
riendas envolver --estado / --quitar
```
Crea `~/.config/riendas/envoltorio.sh` y lo carga desde `~/.bashrc` (y `~/.zshrc` si existe). Desde la próxima terminal, escribir `claude` lo arranca dentro de un grupo con límite. Si ya estás dentro de `riendas ia`, no anida otro grupo. Para saltártelo una vez: `command claude`.
Dentro de `riendas ia` abres tu agente (claude, aider, codex...). Todo lo que lance, aunque sean nietos escondidos, queda contado y limitado. Cuando el grupo llega al **freno**, el kernel lo ralentiza. Si llega al **máximo**, el kernel mata solo ese grupo y el resto de tu PC sigue normal.

> Con editores tipo VS Code el comando `code` suele pasarle la ventana a una instancia que ya estaba abierta y termina enseguida. En ese caso el límite no queda puesto. Para usarlo, ciérralo antes o usa `riendas limit code -m 6G` sobre la instancia ya abierta.

### Grupos de trabajo
Para cuando lo que se come la RAM no es un proceso sino **tu sesión de trabajo entera**: por ejemplo Android Studio (con gradle y el emulador), VS Code, Claude y el navegador.
```bash
riendas top --mine            # mira cómo se llaman tus programas
riendas grupo plantilla navegador   # listo: cualquier navegador, con el 40 % de la RAM
riendas grupo crear trabajo code claude brave 're:android-studio' -m 70% --auto
riendas grupo armar trabajo   # meter en el grupo lo que ya está abierto
riendas grupo                 # estado: cuánto usa, si está congelado, qué quedó fuera
riendas grupo congelar trabajo   # ¿necesitas la PC para otra cosa? se pausa todo, sin perder nada
riendas grupo reanudar trabajo
riendas grupo limite trabajo -m 60%
riendas grupo parar trabajo   # cerrar todos sus programas
riendas grupo crear trabajo --abrir android-studio code   # y luego: riendas grupo abrir trabajo
```
También desde la ventana (pestaña Resumen) y desde el menú de la bandeja.
- Todo lo que lancen esos programas (gradle, el emulador, pestañas, terminales de VS Code y lo que corra en ellas) queda dentro del grupo solo.
- Con **freno** (`mem_high`, por defecto el 85 % del máximo) el grupo se ralentiza al acercarse al límite, pero el resto de tu PC sigue fluida. Si llega al **máximo**, el kernel cierra lo más pesado *del grupo* (normalmente una pestaña o un proceso de gradle), no tu escritorio.
- Con `--auto`, el vigilante mete en el grupo los programas que abras después.
- Un programa que ya esté en otro grupo de Riendas (por ejemplo, limitado a mano o en `riendas ia`) se queda donde está.
- `procesos` acepta el nombre exacto del proceso o `re:expresión`, que busca en el nombre y en la línea de comandos.

### Matar procesos
```bash
riendas top                   # lo que más consume (RAM propia y RAM de todo su árbol)
riendas kill 12345            # por PID, con todos sus hijos
riendas kill node             # por nombre (pregunta antes)
riendas kill vite -y          # por texto en el comando, sin preguntar
riendas kill --port 3000      # lo que esté escuchando en el puerto 3000
riendas kill 12345 -f         # forzado (SIGKILL directo)
riendas puertos               # quién escucha en qué puerto
riendas huerfanos --kill      # servidores/builds que quedaron colgados sin su terminal
```
Para matar un árbol, Riendas primero **lo congela** (así no puede lanzar procesos nuevos), luego pide el cierre limpio, y si algo no responde en 3 s lo fuerza. Nunca cierra tu escritorio, tu terminal ni a sí mismo. La lista de protegidos está en la configuración.

### Limitar algo que ya está corriendo
```bash
riendas limit 12345 -m 2G
riendas limit node -m 3G --cpu 100
```
Funciona con programas abiertos desde el escritorio o desde una terminal gráfica. Si el proceso viene de una TTY o de SSH, systemd no deja moverlo. En ese caso relánzalo con `riendas run` o ponle una regla en el vigilante.

### Botón de pánico con atajo de teclado
Crea un atajo personalizado en tu escritorio con el comando:
```
/home/TU_USUARIO/.local/bin/riendas panic --hard
```
- **GNOME:** Configuración → Teclado → Atajos de teclado → Atajos personalizados → `+`
- **KDE:** Preferencias del sistema → Atajos → Añadir comando
- **XFCE:** Configuración → Teclado → Atajos de aplicaciones

`panic` para todos los grupos de IA (no toca los grupos de trabajo). Con `--hard` además cierra los huérfanos de desarrollo y tu proceso más pesado (que no esté protegido).

### Congelar en vez de matar
```bash
riendas congelar trabajo      # un grupo de trabajo
riendas congelar riendas-ia   # un grupo con límite (basta el inicio del nombre)
riendas congelar 12345        # un proceso y sus hijos
riendas reanudar 12345        # (sin nada: lista lo que tienes congelado)
```
Lo congelado sigue en memoria pero no usa CPU ni crece. Útil si la IA lanzó un build pesado justo cuando necesitas la PC. Riendas no te deja congelar el grupo desde el que lo estás ejecutando (te congelarías a ti mismo): hazlo desde la bandeja, la ventana u otra terminal.

### Historial
```bash
riendas log                   # últimos 40 sucesos
riendas log --hoy
riendas log --todo --json
```
Guarda en `~/.local/state/riendas/historial.jsonl` qué se cerró, congeló, avisó o metió en un grupo, cuándo, por qué y quién (vigilante, bandeja, ventana o comando).

### Vigilante
```bash
systemctl --user status riendas-watch
journalctl --user -u riendas-watch -f      # ver qué hace en vivo
riendas watch --dry-run                    # probar reglas sin matar nada
```
Hace esto:
1. **Reglas** (en `config.toml`): por ejemplo, "si un node con vite pasa de 2G, ciérralo". Antes de actuar exige `strikes` revisiones seguidas por encima del límite, para que un pico puntual no dispare nada. Acciones: `term`, `kill`, `freeze`, `notify` y **`ask`**, que te pregunta con una notificación: *"vite pasa de 2G → [Matar] [Darle +1G] [Congelar] [Ignorar]"*. Si no contestas, no vuelve a preguntar en 5 minutos.
2. **Fugas de memoria:** avisa (con botones) si un proceso crece sin parar durante `leak_minutes` y sube al menos `leak_growth`, antes de que llegue a ningún límite.
3. **Servidores abandonados:** con `orphan_minutes` > 0, cierra solos los servidores de desarrollo huérfanos (vite, next dev, uvicorn, webpack…) que lleven ese tiempo sin su terminal. Nunca toca programas gráficos ni lo que esté en un grupo.
4. **Grupos de trabajo con `auto`:** mete en su grupo lo que abras después.
5. **Emergencia:** si la RAM disponible baja del `min_available_percent`, primero para el grupo de IA que más consume y, si no hay ninguno, cierra tu proceso más pesado no protegido.

Todo queda en el historial (`riendas log`).

Para gastar poco en PCs lentas, con RAM de sobra revisa cada `interval_idle` (6 s) y cuando escasea cada `interval` (2 s). Lee un solo archivo por proceso y recuerda lo que no cambia: gasta alrededor de un 0,3 % de un núcleo y ~20 MB.

Después de editar la configuración: `systemctl --user restart riendas-watch`.

### Limpieza
```bash
riendas clean                 # ver tareas y cuánto ocuparía cada una
riendas clean --user          # cachés de desarrollo + papelera (sin root)
riendas clean apt journal     # tareas de sistema (pide contraseña)
riendas clean swap            # devuelve la swap a la RAM, solo si cabe
riendas clean --user --dry-run
```
Algo importante: Linux usa la RAM libre como caché de disco **a propósito** y la suelta sola cuando otro programa la necesita. Por eso `drop` existe pero casi nunca mejora nada. Lo que de verdad libera RAM es cerrar o limitar procesos. Lo que de verdad libera disco son las cachés.

### Servicios, Wi-Fi y Bluetooth
```bash
riendas servicios                       # los que están encendidos, los que más RAM gastan primero
riendas servicios --todos               # también los apagados
riendas servicios apagar bluetooth cups # se paran ya y no vuelven a arrancar al reiniciar
riendas servicios encender cups
riendas servicios --sesion              # solo los de tu sesión (systemctl --user, sin contraseña)
riendas wifi off                        # o on; igual con: riendas bluetooth off
```
Apagar un servicio es `systemctl disable --now`, y también se apagan su `.socket` y su `.path`: si no, lo vuelven a despertar (le pasa a cups). Los servicios *static* (los arranca otro, sin sección `[Install]`) no se pueden desactivar, así que se enmascaran (`mask`). Encenderlos deshace todo eso.

Los imprescindibles para arrancar, entrar o tener escritorio (systemd, dbus, el gestor de sesión, polkit, gnome-shell, pipewire…) no se pueden apagar, y el ayudante con privilegios lo comprueba otra vez por su cuenta. Para apagar algo delicado, como NetworkManager, se pide confirmación. Las radios se apagan con `rfkill`, sin contraseña, y siguen igual al reiniciar.

Riendas apunta lo que apagó, y `riendas desinstalar` lo vuelve a encender.

## Desinstalar
```bash
riendas desinstalar          # deshace todo lo que Riendas configuró (pregunta antes)
riendas desinstalar --todo   # ...y borra también tu configuración e historial
sudo apt remove riendas
```
`riendas desinstalar` desactiva el vigilante y la bandeja al iniciar sesión, quita el envoltorio de `~/.bashrc`/`~/.zshrc` y las reservas de memoria del escritorio, vuelve a encender los servicios que apagaste con Riendas, y con tu contraseña deshace la protección de `user.slice` y la zram.

Si te saltas ese paso, no pasa nada grave:
- **`apt remove` deshace la parte de sistema:** la protección del escritorio y la zram (solo los archivos que creó Riendas; una zram configurada a mano no se toca). El paquete `systemd-zram-generator` queda marcado como automático, así que `sudo apt autoremove` lo quita.
- **Tus comandos siguen funcionando:** si el envoltorio quedó en `~/.bashrc`, `claude`, `aider`… se ejecutan normal, sin límite, cuando Riendas ya no está.
- **En tu carpeta personal quedan archivos sueltos sin efecto:** tu configuración, el historial y las reservas del escritorio. Las reservas no hacen nada sin la parte de sistema. `apt` nunca toca tu carpeta personal; bórralos con `riendas desinstalar --todo` antes de quitar el paquete, o a mano: `~/.config/riendas`, `~/.local/state/riendas`, `~/.cache/riendas` y `~/.config/systemd/user/*.d/50-riendas-proteger.conf`.
- **Los servicios que apagaste siguen apagados:** enciéndelos con `sudo systemctl unmask NOMBRE && sudo systemctl enable --now NOMBRE` (sin `sudo` y con `--user` si eran de tu sesión). La lista de los del sistema está en `/var/lib/riendas/servicios-apagados`.
- **Los grupos activos** (programas metidos en grupos, límites puestos) duran hasta que cierras esos programas o reinicias.

## Detalles técnicos
- **Python 3.11+**, `psutil` y `textual`; la ventana usa GTK4 + libadwaita 1.2+ (PyGObject) y la bandeja GTK3 + AyatanaAppIndicator, en un proceso aparte porque GTK3 y GTK4 no pueden convivir en el mismo. Los límites se aplican con **cgroups v2 a través de systemd en modo usuario**, sin root: `systemd-run --user --scope` para lanzar y la API D-Bus `StartTransientUnit` para adoptar procesos ya abiertos. Los grupos de trabajo son slices (`riendas.slice/riendas-<nombre>.slice`) y congelar usa `systemctl --user freeze`.
- Las tareas de root pasan por `root_helper.py`, que solo acepta una lista fija de acciones (`apt`, `journal`, `swap`, `drop`), con `pkexec` o `sudo`.
- La RAM que se muestra es RSS. En programas con memoria compartida, como Chrome, la suma del árbol puede salir algo inflada.
- Recomendado como red de seguridad extra: `sudo apt install earlyoom`. Es compatible con Riendas.

## Configuración
```bash
riendas config            # dónde está y si existe
riendas config --init     # crearla desde el ejemplo comentado
```
Si no existe, se usan los valores de fábrica.

## Desarrollo y releases
```bash
packaging/deb/build.sh    # construye dist/riendas_<versión>_all.deb
python3 -m unittest discover -s tests -p 'test_*.py'   # pruebas (no tocan el sistema)
PYTHONPATH=. python3 tests/gui_smoke.py                 # prueba de humo de la ventana
```
Para publicar una versión: cambia `__version__` en `riendas/__init__.py`, haz commit y luego
```bash
git tag v0.3.0 && git push origin v0.3.0
```
GitHub Actions construye el `.deb`, lo prueba instalándolo en Debian 12, Debian 13 y Ubuntu 24.04, y crea el release con el `.deb` adjunto.

## Licencia
MIT. Ver [LICENSE](LICENSE).
