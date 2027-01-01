"""The Zendesk plugin: plugin.yaml beside this file, its tools in articles.py."""

from ops_plugin_sdk import Plugin

from . import articles as articles

plugin = Plugin.beside(__file__)
