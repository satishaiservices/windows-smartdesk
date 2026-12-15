"""About Me dialog presenting Satish Yadav's full profile and contact links."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.paths import get_icons_dir
from core.theme_manager import ThemePalette, _construct_qpalette, _construct_stylesheet


ICONS_DIR = get_icons_dir()


class AboutDialog(QDialog):
    """Modal 'About Me' dialog accessible from both Parent and Child screens."""

    def __init__(self, palette: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("About SmartDesk & Developer")
        self.setModal(True)
        self.setMinimumWidth(540)
        self.setMaximumWidth(620)
        parent_icon = ICONS_DIR / "smartdesk_parent.ico"
        if parent_icon.exists():
            self.setWindowIcon(QIcon(str(parent_icon)))

        self.setPalette(_construct_qpalette(palette))
        self.setStyleSheet(_construct_stylesheet(palette))
        self._build_ui(palette)

    def _build_ui(self, pal: ThemePalette) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 20)
        root.setSpacing(16)

        # Header block with SmartDesk emblem & author name
        header = QHBoxLayout()
        header.setSpacing(16)

        icon_label = QLabel()
        png_path = ICONS_DIR / "smartdesk_parent.png"
        if png_path.exists():
            pixmap = QPixmap(str(png_path)).scaled(
                64, 64, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            icon_label.setPixmap(pixmap)
        icon_label.setFixedSize(64, 64)
        header.addWidget(icon_label, alignment=Qt.AlignmentFlag.AlignTop)

        title_col = QVBoxLayout()
        title_col.setSpacing(4)
        name_lbl = QLabel("Satish Yadav")
        name_lbl.setStyleSheet(f"font-size: 21px; font-weight: 700; color: {pal.text_primary};")
        role_lbl = QLabel("Sr. Software Development Engineer & Freelance Technical Consultant")
        role_lbl.setWordWrap(True)
        role_lbl.setStyleSheet(f"font-size: 13px; font-weight: 600; color: {pal.text_secondary};")
        app_lbl = QLabel("Creator of SmartDesk — Unified 6-in-1 Windows 11 Desktop Suite")
        app_lbl.setStyleSheet(f"font-size: 12px; color: {pal.text_muted};")
        title_col.addWidget(name_lbl)
        title_col.addWidget(role_lbl)
        title_col.addWidget(app_lbl)
        header.addLayout(title_col, 1)
        root.addLayout(header)

        # Experience & Education card
        profile_card = QFrame()
        profile_card.setObjectName("PanelSurface")
        profile_layout = QVBoxLayout(profile_card)
        profile_layout.setContentsMargins(16, 14, 16, 14)
        profile_layout.setSpacing(8)

        exp_lbl = QLabel(
            "<b>Experience:</b> 14+ years of software engineering &amp; architecture experience "
            "across startups and global MNCs including <b>Taboola</b> and <b>MSN</b>."
        )
        exp_lbl.setWordWrap(True)

        edu_lbl = QLabel(
            "<b>Education &amp; Honors:</b><br>"
            "&bull; M.Tech CSE <b>Gold Medalist</b> (MMU Mullana, 2018)<br>"
            "&bull; B.Tech IT <b>First Position</b> (RTU Kota, 2012)"
        )
        edu_lbl.setWordWrap(True)

        cert_lbl = QLabel(
            "<b>Certifications:</b> AWS, Azure, GCP, Cisco CCNA/CCNP, CompTIA A+/N+/Linux+"
        )
        cert_lbl.setWordWrap(True)

        for lbl in (exp_lbl, edu_lbl, cert_lbl):
            lbl.setTextFormat(Qt.TextFormat.RichText)
            lbl.setStyleSheet(f"color: {pal.text_primary}; font-size: 13px; line-height: 1.4;")
            profile_layout.addWidget(lbl)

        root.addWidget(profile_card)

        # Clickable links card
        links_card = QFrame()
        links_card.setObjectName("PanelSurface")
        links_layout = QVBoxLayout(links_card)
        links_layout.setContentsMargins(16, 14, 16, 14)
        links_layout.setSpacing(6)

        links_title = QLabel("Connect & Contact")
        links_title.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {pal.text_secondary};")
        links_layout.addWidget(links_title)

        link_color = pal.accent
        links_html = (
            f"<b>Website:</b> <a href='https://www.satishyadav.in' style='color:{link_color};'>"
            f"https://www.satishyadav.in</a><br>"
            f"<b>LinkedIn:</b> <a href='https://www.linkedin.com/in/satish-yadav-69133317a/' style='color:{link_color};'>"
            f"https://www.linkedin.com/in/satish-yadav-69133317a/</a><br>"
            f"<b>Email:</b> <a href='mailto:hello@satishyadav.in' style='color:{link_color};'>"
            f"hello@satishyadav.in</a><br>"
            f"<b>Phone:</b> <a href='tel:+919738330729' style='color:{link_color};'>"
            f"+91-973-833-0729</a>"
        )
        links_lbl = QLabel(links_html)
        links_lbl.setObjectName("AboutLinksLabel")
        links_lbl.setTextFormat(Qt.TextFormat.RichText)
        links_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        links_lbl.setOpenExternalLinks(True)
        links_lbl.setWordWrap(True)
        links_lbl.setStyleSheet(f"color: {pal.text_primary}; font-size: 13px;")
        links_layout.addWidget(links_lbl)

        root.addWidget(links_card)

        # Footer Close button
        footer = QHBoxLayout()
        footer.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.setObjectName("AccentButton")
        close_btn.setMinimumWidth(96)
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)
