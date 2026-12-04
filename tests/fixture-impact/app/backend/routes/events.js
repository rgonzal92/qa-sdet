const express = require('express');
const service = require('../services/eventService');

const router = express.Router();

router.get('/api/events', (req, res) => res.json(service.list()));
router.get('/api/events/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/events/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
