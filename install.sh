#!/bin/sh
# Installe le lanceur « NanoVNA » dans le menu de l'utilisateur (sans sudo).
# Dépendances Ubuntu : python3-gi gir1.2-gtk-4.0 python3-cairo python3-numpy python3-serial
# Accès au port série : l'utilisateur doit être dans le groupe dialout.
set -e
ICI=$(cd "$(dirname "$0")" && pwd)
mkdir -p ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps ~/.local/bin
cp "$ICI/data/nanovna-linux.svg" ~/.local/share/icons/hicolor/scalable/apps/nanovna-linux.svg
ln -sf "$ICI/nanovna-linux" ~/.local/bin/nanovna-linux
cat > ~/.local/share/applications/fr.f4hxn.NanoVNA.desktop <<FIN
[Desktop Entry]
Type=Application
Name=NanoVNA
Comment=Mesures d'antennes avec le NanoVNA : ROS, Smith, impédance, S21
Exec=$ICI/nanovna-linux
Icon=nanovna-linux
Terminal=false
Categories=HamRadio;Science;Electronics;
Keywords=VNA;antenne;ROS;SWR;Smith;radioamateur;
StartupWMClass=fr.f4hxn.NanoVNA
FIN
update-desktop-database ~/.local/share/applications 2>/dev/null || true
gtk-update-icon-cache -q ~/.local/share/icons/hicolor 2>/dev/null || true
id -nG | grep -qw dialout || echo "Attention : ajoutez-vous au groupe dialout (sudo usermod -aG dialout $USER), puis reconnectez-vous."
echo "NanoVNA installé : menu des applications, ou commande nanovna-linux."
