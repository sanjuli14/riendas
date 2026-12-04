# Riendas

Herramienta para Debian que mantiene a raya los procesos que se comen la PC, sobre todo los que una IA lanza "por gusto": servidores de desarrollo que quedan corriendo, builds pesados, Chrome headless, etc.

- **Matar rápido** un proceso con **todos sus hijos**, por PID, nombre o puerto.
- **Límite de RAM/CPU** de verdad (cgroups v2): lo que corra dentro no puede tumbar tu PC.
- **Terminal para la IA**: todo lo que el agente ejecute ahí hereda el límite.
- **Vigilante** en segundo plano: reglas por proceso y actuación de emergencia si la RAM se agota.
- **Limpieza**: cachés de pip/npm/etc., papelera, apt, logs y swap.
- **Ventana gráfica** (GTK4 + libadwaita) para verlo y configurarlo todo, e **ícono en la bandeja** con la RAM y el botón de pánico.
- **Interfaz interactiva** en la terminal, y comandos sueltos para scripts y atajos.

## Instalación

Requisitos: Debian 12 o superior (o una derivada como Ubuntu 24.04+, Mint o MX) con escritorio y systemd.

### Opción 1: paquete .deb (recomendada)

Descarga el `.deb` de la [última versión](https://github.com/sanjuli14/riendas/releases/latest) e instálalo:

```bash
sudo apt install ./riendas_*_all.deb
riendas doctor
riendas config --init                          # crea ~/.config/riendas/config.toml
systemctl --user enable --now riendas-watch    # activa el vigilante (opcional)
```

`apt` instala solo las dependencias (`python3-psutil`, `python3-textual`, GTK4/libadwaita, AppIndicator, `libnotify-bin`, `pkexec`). El paquete además delega memoria, CPU e IO a los usuarios en systemd. Si `riendas doctor` dice que faltan controladores, **cierra sesión y vuelve a entrar**.

Para desinstalar: `sudo apt remove riendas`.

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

Para desinstalar: `./uninstall.sh` (deja tu configuración) o `./uninstall.sh --todo`.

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
Cuatro pestañas:
- **Resumen:** RAM, swap y grupos con límite en vivo (cambiar límite o parar cada grupo), interruptor del vigilante, bandeja al iniciar sesión y botones de pánico.
- **Procesos:** tabla ordenable con filtro y vistas de todos / puertos / huérfanos. Terminar, forzar o limitar el proceso seleccionado.
- **Configuración:** límites de la terminal IA, ajustes del vigilante, procesos protegidos y reglas, sin tocar el archivo a mano. Al guardar valida todo, deja una copia `config.toml.bak` la primera vez y reinicia el vigilante si está activo.
- **Limpieza:** cada tarea con su tamaño estimado; las de sistema piden contraseña.

### Bandeja del sistema
```bash
riendas tray
```
Muestra el % de RAM junto al reloj (el ícono se pone rojo si queda menos del 15 % disponible) y un menú con: abrir la ventana, terminal IA, pánico, pánico fuerte y activar o desactivar el vigilante. Para que arranque con la sesión, actívalo en la pestaña Resumen.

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
| `s` | Ordenar por RAM → RAM del árbol → CPU |
| `/` | Filtrar |
| `c` | Limpiar cachés de desarrollo y papelera |
| `p` | Pánico: parar todos los grupos con límite |
| `q` | Salir |

### Lo más útil para trabajar con IA
```bash
riendas ia                    # terminal limitada (por defecto 4G máx, freno en 3G, sin swap, 2 núcleos)
riendas ia -m 6G --cpu 400    # con otros límites
riendas ia --ventana          # abrirla en una ventana de terminal nueva
riendas run -m 2G -- npm run dev     # un comando concreto con límite
riendas grupos                # ver los grupos activos y cuánto usan
riendas stop all              # cerrar todo lo que hay dentro de los grupos
```
Dentro de `riendas ia` abres tu agente (claude, aider, codex...). Todo lo que lance, aunque sean nietos escondidos, queda contado y limitado. Cuando el grupo llega al **freno**, el kernel lo ralentiza. Si llega al **máximo**, el kernel mata solo ese grupo y el resto de tu PC sigue normal.

> Con editores tipo VS Code el comando `code` suele pasarle la ventana a una instancia que ya estaba abierta y termina enseguida. En ese caso el límite no queda puesto. Para usarlo, ciérralo antes o usa `riendas limit code -m 6G` sobre la instancia ya abierta.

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

`panic` para todos los grupos de IA. Con `--hard` además cierra los huérfanos de desarrollo y tu proceso más pesado (que no esté protegido).

### Vigilante
```bash
systemctl --user status riendas-watch
journalctl --user -u riendas-watch -f      # ver qué hace en vivo
riendas watch --dry-run                    # probar reglas sin matar nada
```
Hace dos cosas:
1. **Reglas** (en `config.toml`): por ejemplo, "si un node con vite pasa de 2G, ciérralo". Antes de actuar exige `strikes` revisiones seguidas por encima del límite, para que un pico puntual no dispare nada.
2. **Emergencia:** si la RAM disponible baja del `min_available_percent`, primero para el grupo de IA que más consume y, si no hay ninguno, cierra tu proceso más pesado no protegido.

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

## Detalles técnicos
- **Python 3.11+**, `psutil` y `textual`; la ventana usa GTK4 + libadwaita 1.2+ (PyGObject) y la bandeja GTK3 + AyatanaAppIndicator, en un proceso aparte porque GTK3 y GTK4 no pueden convivir en el mismo. Los límites se aplican con **cgroups v2 a través de systemd en modo usuario**, sin root: `systemd-run --user --scope` para lanzar y la API D-Bus `StartTransientUnit` para adoptar procesos ya abiertos.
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
```
Para publicar una versión: cambia `__version__` en `riendas/__init__.py`, haz commit y luego
```bash
git tag v0.2.0 && git push origin v0.2.0
```
GitHub Actions construye el `.deb`, lo prueba instalándolo en Debian 12, Debian 13 y Ubuntu 24.04, y crea el release con el `.deb` adjunto.

## Licencia
MIT. Ver [LICENSE](LICENSE).
