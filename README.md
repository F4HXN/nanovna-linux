# NanoVNA pour Ubuntu

Appli GTK4 pour piloter le NanoVNA en USB depuis le PC : réglage d'antennes, mesure de filtres et de câbles.
Elle est essayée sur un **NanoVNA-F V2** (firmware 0.6.0, de 50 kHz à 3 GHz). Elle doit aussi marcher sur les
NanoVNA-H et H4, qui ont le même shell série, mais avec 101 points par passe.

## Lancer

```sh
./install.sh        # lanceur « NanoVNA » dans le menu, icône, commande nanovna-linux (sans sudo)
./nanovna-linux     # ou directement depuis le dépôt
```

Dépendances Ubuntu : `python3-gi gir1.2-gtk-4.0 python3-cairo python3-numpy python3-serial`.
L'utilisateur doit être dans le groupe `dialout`.

## Ce que fait l'appli

- **Connexion automatique** : l'appli trouve le NanoVNA dès qu'il est branché, et le retrouve s'il est
  débranché puis rebranché. Elle affiche le modèle, le firmware, le numéro de série et la batterie.
- **Plage** :
  - choix d'une bande radioamateur (160 m à 23 cm, la bande au centre avec de la marge de chaque côté),
    de l'HF entière, ou de toute la plage de l'appareil ;
  - saisie libre, par exemple `7,1`, `145.5M`, `433k` ou `1,2G`.
- **Points** : de 51 à 1001. Au-delà de ce que l'appareil accepte en une fois (201 sur le F V2), le
  balayage est découpé en plusieurs passes puis recollé.
- **Vues** :
  - **ROS**, avec repères à 1,5 et 2 et la bande grisée ;
  - **pertes de retour** (S11 en dB) ;
  - **abaque de Smith**, avec le cercle ROS 2 ;
  - **impédance** : R, X et |Z| ;
  - **transmission S21** : port 2, si la case est cochée.
- **Marqueur** :
  - placement par clic ou en glissant sur n'importe quelle vue, ou avec les flèches ← → (Maj : pas de 10) ;
  - affiche le ROS, les pertes de retour, l'impédance R ± jX, |Z|, la bobine ou le condensateur
    équivalent, Γ et S21.
- **Résumé** : le ROS minimal, les plages où le ROS reste sous 1,5 et sous 2, et les résonances
  (X = 0) avec leur R.
- **Mesure continue**, et **trace figée** en pointillé pour comparer avant et après un réglage.
- **Calibration guidée** sur la plage choisie : ouvert, court-circuit, charge, liaison (facultative),
  puis enregistrement dans un emplacement de l'appareil. L'appli prévient quand la plage mesurée sort
  de la plage calibrée, car les valeurs sont alors fausses.
- **Exports** :
  - Touchstone `.s1p` / `.s2p` ;
  - CSV avec les grandeurs calculées ;
  - PNG du graphique ;
  - **copie de l'écran du NanoVNA** en PNG.

## Bon à savoir

- **Plage de l'appareil** : la commande `scan` modifie la plage affichée sur le NanoVNA. Quand on ferme
  l'appli, même par Ctrl+C ou `kill`, elle remet la plage trouvée au branchement. Après une calibration
  faite depuis l'appli, elle laisse la nouvelle plage.
- **Plage calibrée** : l'appareil n'indique pas sur quelle plage il est calibré. L'appli suppose que
  c'est la plage affichée au branchement, c'est-à-dire celle rechargée à l'allumage.
- **Réglages** : ils sont gardés dans `~/.config/nanovna-linux/reglages.json`.

## Tests

```sh
python3 -m unittest discover -s tests
```

Les tests couvrent les calculs RF et le dialogue avec un faux NanoVNA : connexion, balayage en plusieurs
passes, erreurs et remise de la plage.

## Licence

MIT, voir `LICENSE`.
