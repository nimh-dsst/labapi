.. _installation:

Installation
============

Install ``labapi`` with the extras you need, then configure credentials with
``.env`` or environment variables.

Python Version
--------------

Supports Python 3.11.5 and newer.

Choose an Install Profile
-------------------------

Pick the extras you need:

.. list-table::
   :header-rows: 1

   * - Profile
     - Install Target
     - Use When
   * - Recommended local interactive
     - ``labapi[dotenv,builtin-auth]``
     - You want ``.env`` loading and browser-based ``default_authenticate()``
       for local examples.
   * - Minimal
     - ``labapi``
     - You set environment variables or pass credentials yourself.
   * - Minimal + ``.env`` loading
     - ``labapi[dotenv]``
     - You want :class:`~labapi.client.Client` to read a local ``.env`` file.
   * - Export native backups
     - ``labapi[export]``
     - You want :meth:`~labapi.tree.notebook.Notebook.export` to read native
       LabArchives backup archives.

.. tab-set::

   .. tab-item:: uv

      .. code-block:: bash

         uv add "labapi[dotenv,builtin-auth]"
         uv add labapi
         uv add "labapi[dotenv]"
         uv add "labapi[export]"

   .. tab-item:: poetry

      .. code-block:: bash

         poetry add "labapi[dotenv,builtin-auth]"
         poetry add labapi
         poetry add "labapi[dotenv]"
         poetry add "labapi[export]"

   .. tab-item:: pip

      .. code-block:: bash

         pip install "labapi[dotenv,builtin-auth]"
         pip install labapi
         pip install "labapi[dotenv]"
         pip install "labapi[export]"

.. _optional-deps:

Optional Extras
---------------

``labapi`` has four optional extras:

- ``dotenv`` lets :class:`~labapi.client.Client` read ``LABAPI_API_URL``,
  ``LABAPI_ACCESS_KEYID``, and ``LABAPI_ACCESS_PWD`` from a local ``.env`` file.
- ``builtin-auth`` lets
  :meth:`~labapi.client.Client.default_authenticate` auto-detect and open a
  local browser. Without it, you can still use terminal/manual auth or your own
  callback flow.
- ``export`` installs ``py7zr`` so
  :meth:`~labapi.tree.notebook.Notebook.export` can read native LabArchives
  backup archives. Live ``source="walk"`` exports do not need it.
- ``truststore`` lets ``Client(ssl_host_bundle=True)`` verify TLS
  certificates against the operating system's trust store, for example behind
  a TLS-inspecting proxy. See :ref:`faq`.

Configuration
-------------

If you installed ``dotenv``, create a local ``.env`` file:

.. code-block:: toml

   LABAPI_API_URL="https://api.labarchives.com"
   LABAPI_ACCESS_KEYID="your_access_key"
   LABAPI_ACCESS_PWD="your_access_password"

Without ``dotenv``, set the same variables in your shell:

.. tab-set::

   .. tab-item:: Bash

      .. code-block:: bash

         export LABAPI_API_URL="https://api.labarchives.com"
         export LABAPI_ACCESS_KEYID="your_access_key"
         export LABAPI_ACCESS_PWD="your_access_password"

   .. tab-item:: PowerShell

      .. code-block:: powershell

         $env:LABAPI_API_URL="https://api.labarchives.com"
         $env:LABAPI_ACCESS_KEYID="your_access_key"
         $env:LABAPI_ACCESS_PWD="your_access_password"

   .. tab-item:: Command Prompt

      .. code-block:: bat

         set LABAPI_API_URL=https://api.labarchives.com
         set LABAPI_ACCESS_KEYID=your_access_key
         set LABAPI_ACCESS_PWD=your_access_password

The unprefixed names (``API_URL``, ``ACCESS_KEYID``, ``ACCESS_PWD``) and
``LA_AUTH_BROWSER`` still work but are deprecated and emit a
:class:`DeprecationWarning`.

Related Pages
-------------

- :ref:`first_success_tutorial` for the runnable first script.
- :ref:`first_calls` for authentication and notebook access patterns.
- :ref:`faq` for browser and certificate troubleshooting.
