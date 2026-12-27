import asyncio, json, os, re, secrets, shutil

import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
BRAND = "CryNodes"
HERE = os.path.dirname(os.path.abspath(__file__))
OSES = {
    "ubuntu2404": ("Ubuntu 24.04", "ubuntu/24.04"),
    "ubuntu2204": ("Ubuntu 22.04", "ubuntu/22.04"),
    "debian13": ("Debian 13", "debian/13"),
    "debian12": ("Debian 12", "debian/12"),
    "fedora": ("Fedora", "fedora/44"),
    "rocky9": ("Rocky Linux 9", "rockylinux/9"),
    "alma9": ("AlmaLinux 9", "almalinux/9"),
}

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="cn", intents=intents, help_command=None)
busy = set()


def card(title, text="", color=0x00E5FF):
    e = discord.Embed(title=f"⚡ {title}", description=text, color=color)
    e.set_footer(text=f"{BRAND} • VPS Manager")
    return e


ADMIN_FILE = os.path.join(HERE, "admins.json")
try:
    with open(ADMIN_FILE) as f:
        admins = set(json.load(f))
except FileNotFoundError:
    admins = set()


def is_admin(uid):
    return uid == ADMIN_ID or uid in admins


async def run(*args, timeout=120):
    p = await asyncio.create_subprocess_exec(
        "incus", *args, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(p.communicate(), timeout)
    except asyncio.TimeoutError:
        p.kill()
        raise RuntimeError("Incus timed out")
    if p.returncode:
        raise RuntimeError(err.decode(errors="replace").strip()[-600:])
    return out.decode(errors="replace").strip()


async def sh(name, script, timeout=120):
    return await run("exec", name, "--", "sh", "-c", script, timeout=timeout)


async def instances():
    return [i for i in json.loads(await run("list", "--format", "json"))
            if "user.cn.owner" in i["config"]]


async def info(name):
    for i in await instances():
        if i["name"] == name:
            return i
    raise RuntimeError("VPS not found.")


async def all_vps(uid=None):
    return [i["name"] for i in await instances()
            if uid is None or i["config"]["user.cn.owner"] == str(uid)]


async def resolve(user, name=None):
    mine = await all_vps(None if is_admin(user.id) and name else user.id)
    if name in mine:
        return name
    if not name and len(mine) == 1:
        return mine[0]
    raise RuntimeError("VPS not found. Use cnlist and give the VPS ID.")


SETUP = (
    "hostnamectl set-hostname crynodes 2>/dev/null || echo crynodes >/etc/hostname; "
    "for i in $(seq 30); do getent hosts sshx.io >/dev/null && break; sleep 2; done; "
    "if command -v apt-get >/dev/null; then apt-get update && DEBIAN_FRONTEND=noninteractive "
    "apt-get install -y openssh-server openssh-client curl ca-certificates procps; "
    "else dnf install -y openssh-server openssh-clients procps-ng tar gzip; fi && "
    "curl -sSf https://sshx.io/get | sh"
)


async def create(name, owner, key, ram, cpu, disk, virt):
    args = ["launch", f"images:{OSES[key][1]}", name,
            "-c", f"limits.cpu={cpu}", "-c", f"limits.memory={ram}GiB",
            "-c", f"user.cn.owner={owner}", "-c", f"user.cn.os={key}",
            "-c", f"user.cn.ram={ram}", "-c", f"user.cn.cpu={cpu}",
            "-c", f"user.cn.disk={disk}", "-d", f"root,size={disk}GiB"]
    if virt == "kvm":
        args += ["--vm", "-c", "security.secureboot=false"]
    else:
        args += ["-c", "limits.processes=1000"]
    try:
        await run(*args, timeout=900)
        for _ in range(90):  # a KVM guest needs time to boot
            try:
                await run("exec", name, "--", "true", timeout=15)
                break
            except RuntimeError:
                await asyncio.sleep(3)
        await sh(name, SETUP, timeout=900)
    except Exception:
        try:
            await run("delete", "-f", name)
        except RuntimeError:
            pass
        raise


async def panel_embed(name):
    d = await info(name)
    c, on = d["config"], d["status"] == "Running"
    e = card(name, "🟢 Online" if on else "🔴 Offline", 0x2ECC71 if on else 0xE74C3C)
    e.add_field(name="Type", value="KVM" if d["type"] == "virtual-machine" else "LXC")
    e.add_field(name="OS", value=OSES[c["user.cn.os"]][0])
    e.add_field(name="Plan", value=f"{c['user.cn.ram']} GB RAM • {c['user.cn.cpu']} CPU • {c['user.cn.disk']} GB")
    st = d.get("state") or {}
    if on and st:
        e.add_field(name="Memory", value=f"{st['memory']['usage'] / 1024**2:.0f} MB")
        e.add_field(name="CPU time", value=f"{st['cpu']['usage'] / 1e9:.0f} s")
        e.add_field(name="Processes", value=str(st["processes"]))
    return e


async def background(name, unit, command):
    await sh(name, f"systemctl stop {unit} 2>/dev/null; systemctl reset-failed {unit} 2>/dev/null; rm -f /tmp/{unit}.log; true")
    await run("exec", name, "--", "systemd-run", f"--unit={unit}", "--collect", "sh", "-c",
              f"{command} >/tmp/{unit}.log 2>&1")


async def sshx(name):
    await background(name, "cnsshx", "HOME=/root exec /usr/local/bin/sshx --quiet")
    link = await wait_for_line(name, "/tmp/cnsshx.log", r"https://sshx\.io/s/[\w#,\-]+")
    return f"🌐 Web terminal (keep secret):\n{link}"


async def pinggy(name):
    pw = secrets.token_urlsafe(12)
    await sh(name, f"echo 'root:{pw}' | chpasswd && ssh-keygen -A && mkdir -p /etc/ssh/sshd_config.d && "
             "printf 'PermitRootLogin yes\\nPasswordAuthentication yes\\n' >/etc/ssh/sshd_config.d/00-cn.conf && "
             "(systemctl restart ssh 2>/dev/null || systemctl restart sshd)")
    await background(name, "cnpinggy",
                     "SSH_ASKPASS=/bin/true SSH_ASKPASS_REQUIRE=force exec ssh -p 443 "
                     "-o StrictHostKeyChecking=no -o ServerAliveInterval=30 "
                     "-R0:localhost:22 tcp@free.pinggy.io")
    url = await wait_for_line(name, "/tmp/cnpinggy.log", r"tcp://[\w.\-]+:\d+")
    host, port = url[6:].rsplit(":", 1)
    return f"🔑 SSH (free tunnels expire, rerun for a new one):\n```ssh root@{host} -p {port}```Password: ||{pw}||"


async def wait_for_line(name, path, pattern):
    for _ in range(20):
        await asyncio.sleep(1)
        found = re.search(pattern, await sh(name, f"cat {path} 2>/dev/null; true"))
        if found:
            return found.group()
    raise RuntimeError("Tunnel did not start. Check the VPS internet connection and retry.")


class OSPicker(discord.ui.View):
    def __init__(self, author, action):
        super().__init__(timeout=120)
        self.author, self.action = author, action
        menu = discord.ui.Select(placeholder="🐧 Choose your OS",
                                 options=[discord.SelectOption(label=v[0], value=k) for k, v in OSES.items()])

        async def chosen(i):
            key = menu.values[0]
            self.stop()
            await i.response.edit_message(embed=card("Installing", f"{OSES[key][0]}... first time can take a few minutes."), view=None)
            try:
                result = await self.action(key)
            except Exception as ex:
                result = card("Failed", str(ex)[:1500], 0xE74C3C)
            await i.message.edit(embed=result)

        menu.callback = chosen
        self.add_item(menu)

    async def interaction_check(self, i):
        return i.user.id == self.author.id


class VirtPicker(discord.ui.View):
    def __init__(self, author, next_step):
        super().__init__(timeout=120)
        self.author, self.next_step = author, next_step

    async def interaction_check(self, i):
        return i.user.id == self.author.id

    async def pick(self, i, virt):
        if virt == "kvm" and not os.path.exists("/dev/kvm"):
            return await i.response.send_message(
                "❌ This server has no /dev/kvm (no nested virtualisation). Choose LXC.", ephemeral=True)
        self.stop()
        await i.response.edit_message(embed=card(f"{virt.upper()} selected", "Now choose the OS."),
                                      view=OSPicker(self.author, lambda key: self.next_step(virt, key)))

    @discord.ui.button(label="LXC", emoji="📦", style=discord.ButtonStyle.primary)
    async def lxc(self, i, _): await self.pick(i, "lxc")

    @discord.ui.button(label="KVM", emoji="🖥️", style=discord.ButtonStyle.success)
    async def kvm(self, i, _): await self.pick(i, "kvm")


class Panel(discord.ui.View):
    def __init__(self, name, owner):
        super().__init__(timeout=600)
        self.name, self.owner = name, owner

    async def interaction_check(self, i):
        if i.user.id == self.owner or is_admin(i.user.id):
            return True
        await i.response.send_message("Not your VPS.", ephemeral=True)
        return False

    async def on_error(self, i, error, item):
        await i.followup.send(f"❌ {error}"[:1900], ephemeral=True)

    async def power(self, i, action=None):
        await i.response.defer()
        if action:
            await run(action, self.name)
        await i.message.edit(embed=await panel_embed(self.name))

    @discord.ui.button(label="Start", emoji="▶️", style=discord.ButtonStyle.success)
    async def b_start(self, i, _): await self.power(i, "start")

    @discord.ui.button(label="Stop", emoji="⏹️", style=discord.ButtonStyle.danger)
    async def b_stop(self, i, _): await self.power(i, "stop")

    @discord.ui.button(label="Restart", emoji="🔁")
    async def b_restart(self, i, _): await self.power(i, "restart")

    @discord.ui.button(label="Refresh", emoji="🔄")
    async def b_refresh(self, i, _): await self.power(i)

    @discord.ui.button(label="SSHx", emoji="🌐", style=discord.ButtonStyle.primary, row=1)
    async def b_sshx(self, i, _):
        await i.response.defer(ephemeral=True, thinking=True)
        await i.followup.send(await sshx(self.name), ephemeral=True)

    @discord.ui.button(label="Pinggy SSH", emoji="🔑", style=discord.ButtonStyle.primary, row=1)
    async def b_pinggy(self, i, _):
        await i.response.defer(ephemeral=True, thinking=True)
        await i.followup.send(await pinggy(self.name), ephemeral=True)

    @discord.ui.button(label="Reinstall", emoji="💿", style=discord.ButtonStyle.danger, row=1)
    async def b_reinstall(self, i, _):
        await i.response.send_message("⚠️ Picking an OS **erases all data**.",
                                      view=OSPicker(i.user, lambda k: reinstall(self.name, k)), ephemeral=True)


async def reinstall(name, key):
    if name in busy:
        raise RuntimeError("This VPS is already being reinstalled.")
    busy.add(name)
    try:
        d = await info(name)
        c = d["config"]
        virt = "kvm" if d["type"] == "virtual-machine" else "lxc"
        temp = f"cn-{secrets.token_hex(3)}"
        # install the new one first, so a failure keeps the old VPS
        await create(temp, c["user.cn.owner"], key, c["user.cn.ram"], c["user.cn.cpu"], c["user.cn.disk"], virt)
        await run("delete", "-f", name)
        await run("stop", temp, timeout=180)
        await run("rename", temp, name)
        await run("start", name)
        return card("Reinstalled", f"`{name}` now runs **{OSES[key][0]}**.")
    finally:
        busy.discard(name)


@bot.event
async def on_ready():
    await bot.change_presence(activity=discord.Game("cnhelp | CryNodes"))
    print(f"Logged in as {bot.user}")


@bot.command()
async def help(ctx):
    e = card("CryNodes Command Center", "Prefix: `cn`")
    e.add_field(name="🖥️ My VPS", inline=False, value="`cnlist` `cnmanage [id]` `cnstats [id]`")
    e.add_field(name="⚙️ Power", inline=False, value="`cnstart [id]` `cnstop [id]` `cnrestart [id]` `cnreinstall [id]`")
    e.add_field(name="🔌 Access", inline=False, value="`cnsshx [id]` `cnssh [id]` (Pinggy)")
    e.add_field(name="📊 Info", inline=False, value="`cnping` `cnnode` `cnos`")
    e.add_field(name="👑 Admin", inline=False, value="`cndeploy <ramGB> <cpu> <diskGB> [@user]` `cndelete <id>`\n`cnadmin-add @user` `cnadmin-remove @user` `cnadmin-list`")
    await ctx.send(embed=e)


@bot.command()
async def deploy(ctx, ram: int, cpu: int, disk: int, member: discord.Member = None):
    if not is_admin(ctx.author.id):
        return await ctx.send("👑 Admin only.")
    host_ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024**3
    free_disk = shutil.disk_usage("/").free / 1024**3
    if not (1 <= ram <= host_ram and 1 <= cpu <= os.cpu_count() and 1 <= disk <= free_disk):
        return await ctx.send(f"Limits: RAM 1-{int(host_ram)} GB, CPU 1-{os.cpu_count()}, disk 1-{int(free_disk)} GB")
    owner = member or ctx.author

    async def action(virt, key):
        name = f"cn-{secrets.token_hex(3)}"
        await create(name, owner.id, key, ram, cpu, disk, virt)
        return card("VPS Deployed 🚀", f"ID: `{name}`\nOwner: {owner.mention}\nType: {virt.upper()}\nOS: {OSES[key][0]}\nUse `cnmanage {name}`", 0x2ECC71)

    await ctx.send(embed=card("New VPS", f"{ram} GB RAM • {cpu} CPU • {disk} GB"), view=VirtPicker(ctx.author, action))


@bot.command(name="list")
async def list_cmd(ctx):
    names = await all_vps(None if is_admin(ctx.author.id) else ctx.author.id)
    await ctx.send(embed=card("VPS List", "\n".join(f"`{n}`" for n in names)[:4000] or "No VPS yet."))


@bot.command(aliases=["stats"])
async def manage(ctx, name=None):
    name = await resolve(ctx.author, name)
    owner = int((await info(name))["Config"]["Labels"]["cn.owner"])
    await ctx.send(embed=await panel_embed(name), view=Panel(name, owner))


async def power_cmd(ctx, action, name):
    name = await resolve(ctx.author, name)
    await run(action, name)
    await ctx.send(embed=await panel_embed(name))


@bot.command()
async def start(ctx, name=None): await power_cmd(ctx, "start", name)


@bot.command()
async def stop(ctx, name=None): await power_cmd(ctx, "stop", name)


@bot.command()
async def restart(ctx, name=None): await power_cmd(ctx, "restart", name)


@bot.command(name="reinstall")
async def reinstall_cmd(ctx, name=None):
    name = await resolve(ctx.author, name)
    await ctx.send(f"⚠️ Picking an OS **erases all data** on `{name}`.",
                   view=OSPicker(ctx.author, lambda k: reinstall(name, k)))


async def access(ctx, maker, name):
    name = await resolve(ctx.author, name)
    await ctx.send("⏳ Opening tunnel...")
    await ctx.author.send(await maker(name))
    await ctx.send("📬 Check your DMs.")


@bot.command(name="sshx")
async def sshx_cmd(ctx, name=None): await access(ctx, sshx, name)


@bot.command(name="ssh", aliases=["pinggy"])
async def ssh_cmd(ctx, name=None): await access(ctx, pinggy, name)


@bot.command()
async def delete(ctx, name):
    if not is_admin(ctx.author.id):
        return await ctx.send("👑 Admin only.")
    name = await resolve(ctx.author, name)
    await run("rm", "-f", name)
    await ctx.send(f"🗑️ Deleted `{name}`")


def save_admins():
    with open(ADMIN_FILE, "w") as f:
        json.dump(sorted(admins), f)


@bot.command(name="admin-add")
async def admin_add(ctx, user: discord.User):
    if ctx.author.id != ADMIN_ID:
        return await ctx.send("👑 Only the main owner can add admins.")
    if user.bot:
        return await ctx.send("Bots can't be admins.")
    admins.add(user.id)
    save_admins()
    await ctx.send(f"✅ {user.mention} is now a bot admin.")


@bot.command(name="admin-remove")
async def admin_remove(ctx, user: discord.User):
    if ctx.author.id != ADMIN_ID:
        return await ctx.send("👑 Only the main owner can remove admins.")
    admins.discard(user.id)
    save_admins()
    await ctx.send(f"Removed {user.mention} from admins.")


@bot.command(name="admin-list")
async def admin_list(ctx):
    if not is_admin(ctx.author.id):
        return await ctx.send("👑 Admin only.")
    await ctx.send(embed=card("Bot Admins", "\n".join(f"<@{i}>" for i in [ADMIN_ID, *admins])))


@bot.command()
async def ping(ctx):
    await ctx.send(f"🏓 {round(bot.latency * 1000)} ms")


@bot.command()
async def node(ctx):
    d = shutil.disk_usage("/")
    await ctx.send(embed=card("Node Status", f"CPU cores: {os.cpu_count()}\nLoad: {os.getloadavg()[0]:.2f}\n"
                   f"Disk: {d.used // 1024**3}/{d.total // 1024**3} GB\nVPS count: {len(await all_vps())}"))


@bot.command(name="os")
async def os_cmd(ctx):
    await ctx.send(embed=card("Available OS", "\n".join(f"🐧 {v[0]}" for v in OSES.values())))


@bot.event
async def on_command_error(ctx, error):
    if not isinstance(error, commands.CommandNotFound):
        await ctx.send(embed=card("Error", str(getattr(error, "original", error))[:1500], 0xE74C3C))


if __name__ == "__main__":
    bot.run(os.environ["DISCORD_TOKEN"])
