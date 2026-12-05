import sys

try:
    import psutil
except ImportError as exc:
    print(f"doesn't seem like psutil is installed\n{exc}")
    sys.exit(1)

print("press enter to print all applications open on the current device")
input()

names = set()
for process in psutil.process_iter(["name"]):
    try:
        name = process.info.get("name")
        if name:
            names.add(name)
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        continue

for name in sorted(names, key=str.casefold):
    print(name)
