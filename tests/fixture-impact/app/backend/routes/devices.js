const express = require('express');
const service = require('../services/deviceService');

const router = express.Router();

router.get('/api/devices', (req, res) => res.json(service.list()));
router.get('/api/devices/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/devices/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
