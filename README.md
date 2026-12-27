# ⚡ CryNodes VPS Bot

Needs an Ubuntu 24.04+ or Debian 13 VPS with root, and Message Content Intent enabled in the Discord Developer Portal.

    git clone https://github.com/YOUR_NAME/YOUR_REPO.git
    cd YOUR_REPO
    sudo bash install.sh

Choose 1, then enter your bot token and Discord user ID. Then type `cnhelp`.
Never commit `.env`.

LXC and KVM run on Incus. KVM needs /dev/kvm (nested virtualisation).
The main owner manages admins with `cnadmin-add @user`.
